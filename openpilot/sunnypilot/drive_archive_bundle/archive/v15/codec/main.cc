#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <chrono>
#include <array>
#include <cerrno>
#include <fstream>
#include <functional>
#include <string>
#include <vector>
#include <memory>
#include <stdexcept>
#include <unistd.h>
#include <media/msm_media_info.h>
#include "system/loggerd/encoder/v4l_decoder.h"
#include "system/loggerd/encoder/v4l_encoder.h"
static constexpr int W=1928,H=1208;
static int output_width=W, output_height=H;
static void check(bool ok,const char *msg){if(!ok)throw std::runtime_error(msg);}
static void write_rows(uint8_t *p,size_t stride,int rows){
 for(int y=0;y<rows;++y) check(fwrite(p+y*stride,1,W,stdout)==W,"write failed");
}
static int decode(const char *file,int limit){
 AVFormatContext *ctx=nullptr;
 check(avformat_open_input(&ctx,file,nullptr,nullptr)>=0,"open input");
 check(avformat_find_stream_info(ctx,nullptr)>=0,"stream info");
 int stream=av_find_best_stream(ctx,AVMEDIA_TYPE_VIDEO,-1,-1,nullptr,0);
 check(stream>=0,"video stream");
 V4LDecoder decoder;
 check(decoder.init(V4LDecoder::DEVICE,W,H,V4L2_PIX_FMT_HEVC,true,V4L2_PIX_FMT_NV12),"init decoder");
 AVPacket *pkt=av_packet_alloc();
 int sent=0,received=0; bool pending=false,eof=false,eos=false;
 auto last=std::chrono::steady_clock::now();
 while(received<limit && (!eos||received<sent)){
   if(!pending&&!eof){
     int rc; do {rc=av_read_frame(ctx,pkt); if(rc>=0&&pkt->stream_index!=stream)av_packet_unref(pkt);} while(rc>=0&&pkt->stream_index!=stream);
     if(rc<0||sent>=limit)eof=true; else pending=true;
   }
   if(pending&&decoder.queuePacket(pkt,sent+1)){++sent;pending=false;av_packet_unref(pkt);}
   if(eof&&!pending&&!eos){decoder.sendEOS();eos=true;}
   V4LDecodedFrame frame;check(decoder.pump(frame,100),"decoder pump");
   if(frame.buf){
     auto b=frame.buf; check(b->sync(VISIONBUF_SYNC_FROM_DEVICE)==0,"cache invalidate");
     check(b->stride>=W && b->height>=H,"invalid dimensions");
     write_rows(b->y,b->stride,H); write_rows(b->uv,b->stride,H/2);
     decoder.releaseFrame(b);++received;last=std::chrono::steady_clock::now();
   }
   check(std::chrono::steady_clock::now()-last<std::chrono::seconds(15),"decoder timeout");
 }
 fprintf(stderr,"Hardware decoded %d frames\n",received);
 check(received==limit && received==sent,"decoder count mismatch");
 av_packet_free(&pkt);avformat_close_input(&ctx);
 return 0;
}
static int encode_frames(int bitrate, const std::function<bool(VisionBuf*,int)> &fill) {
  EncoderInfo info={"archive",20,false,[bitrate](int){
    return EncoderSettings{cereal::EncodeIndex::Type::QCAMERA_H264,bitrate,40,0};
  }};
  SafeQueue<VisionBuf*> available;
  VisionBuf buffers[9];
  unsigned stride=VENUS_Y_STRIDE(COLOR_FMT_NV12,output_width);
  unsigned rows=VENUS_Y_SCANLINES(COLOR_FMT_NV12,output_height);
  unsigned size=VENUS_BUFFER_SIZE(COLOR_FMT_NV12,output_width,output_height);
  for(auto &b:buffers) {
    b.allocate(size);
    b.init_yuv(output_width,output_height,stride,stride*rows);
    available.push(&b);
  }
  int frames=0,packets=0;
  V4LEncoder::Options opts;
  opts.input_format=V4L2_PIX_FMT_NV12;
  opts.packet_callback=[&](uint8_t *p,size_t n,int64_t,bool header,bool){
    if(fwrite(p,1,n,stdout)!=n)abort();
    if(!header)++packets;
  };
  opts.input_done_callback=[&](VisionBuf*b){available.push(b);};
  V4LEncoder encoder(info,output_width,output_height,std::move(opts));
  encoder.encoder_open();
  while(true) {
    VisionBuf *b=available.pop();
    if(!fill(b,frames)) break;
    check(b->sync(VISIONBUF_SYNC_TO_DEVICE)==0,"cache clean");
    VisionIpcBufExtra extra={uint32_t(frames),uint64_t(frames)*50000000,uint64_t(frames)*50000000};
    encoder.encode_frame(b,&extra);
    ++frames;
  }
  encoder.encoder_close();
  fprintf(stderr,"Hardware encoded %d input frames, %d packets\n",frames,packets);
  check(frames==packets,"encoder count mismatch");
  for(auto &b:buffers)b.free();
  return 0;
}

static int encode(int bitrate) {
  return encode_frames(bitrate,[](VisionBuf *b,int){
    size_t count=fread(b->y,1,output_width,stdin);
    if(!count)return false;
    check(count==size_t(output_width),"partial raw frame");
    for(int y=1;y<output_height;++y)
      check(fread(b->y+y*b->stride,1,output_width,stdin)==size_t(output_width),"partial Y");
    for(int y=0;y<output_height/2;++y)
      check(fread(b->uv+y*b->stride,1,output_width,stdin)==size_t(output_width),"partial UV");
    return true;
  });
}

static constexpr size_t LUMA_SIZE=size_t(W)*H;
static constexpr size_t NV12_SIZE=LUMA_SIZE*3/2;

static void read_exact(int fd,uint8_t *data,size_t length) {
  while(length) {
    ssize_t amount=read(fd,data,length);
    if(amount<0&&errno==EINTR)continue;
    check(amount>0,"incomplete compositor input");
    data+=amount;
    length-=amount;
  }
}

static void copy_rows(uint8_t *destination,size_t stride,const uint8_t *source,int rows) {
  for(int row=0;row<rows;++row) {
    memcpy(destination+row*stride,source+row*W,W);
  }
}

struct GridInput {
  char type='?';
  int fd=-1,count=0,leading=0,trailing=0,position=0;
  int gap_remaining=0;
  size_t next_gap=0;
  std::vector<std::pair<int,int>> gaps;
  std::vector<uint8_t> pixels;

  void read_plan(std::istream &plan,int total) {
    plan>>type>>fd;
    check(bool(plan)&&fd>=0,"invalid grid input");
    if(type=='p') {
      pixels.resize(LUMA_SIZE);
      return;
    }
    int gap_count=0;
    plan>>count>>leading>>trailing>>gap_count;
    check(bool(plan)&&type=='c'&&count>0&&leading>=0&&trailing>=0&&gap_count>=0&&gap_count<=count,"invalid camera timing");
    int expected=count+leading+trailing;
    int previous=0;
    for(int i=0;i<gap_count;++i) {
      int at=0,missing=0;
      plan>>at>>missing;
      check(bool(plan)&&at>previous&&at<count&&missing>0,"invalid recorded camera gap");
      gaps.emplace_back(at,missing);
      previous=at;
      expected+=missing;
    }
    check(expected==total,"camera timing does not cover output");
    pixels.resize(NV12_SIZE,128);
    std::fill(pixels.begin(),pixels.begin()+LUMA_SIZE,16);
  }

  void advance(int frame) {
    if(type=='p') {
      read_exact(fd,pixels.data(),pixels.size());
      return;
    }
    if(frame<leading||position==count)return;
    if(next_gap<gaps.size()&&gaps[next_gap].first==position) {
      if(!gap_remaining)gap_remaining=gaps[next_gap].second;
      if(--gap_remaining==0)++next_gap;
      return;
    }
    read_exact(fd,pixels.data(),pixels.size());
    ++position;
  }

  void copy_to(VisionBuf *buffer,int quadrant) const {
    int x=(quadrant%2)*W;
    int y=(quadrant/2)*H;
    uint8_t *luma=buffer->y+y*buffer->stride+x;
    uint8_t *chroma=buffer->uv+(y/2)*buffer->stride+x;
    copy_rows(luma,buffer->stride,pixels.data(),H);
    if(type=='p') {
      for(int row=0;row<H/2;++row)memset(chroma+row*buffer->stride,128,W);
    } else {
      copy_rows(chroma,buffer->stride,pixels.data()+LUMA_SIZE,H/2);
    }
  }

  void verify() const {
    check(type=='p'||position==count,"unconsumed source camera frames");
    uint8_t extra;
    ssize_t amount;
    do {amount=read(fd,&extra,1);} while(amount<0&&errno==EINTR);
    check(amount==0,"unexpected additional compositor input");
  }
};

static void write_progress(const std::string &path,int frame,bool done) {
  std::string temporary=path+".part";
  {
    std::ofstream out(temporary,std::ios::trunc);
    out<<"frame="<<frame<<"\nprogress="<<(done?"end":"continue")<<"\n";
    check(bool(out),"could not write grid progress");
  }
  check(rename(temporary.c_str(),path.c_str())==0,"could not publish grid progress");
}

static int encode_grid(int bitrate,const char *plan_path,const char *progress_path) {
  output_width=2*W;
  output_height=2*H;
  std::ifstream plan(plan_path);
  int total=0;
  plan>>total;
  check(bool(plan)&&total>0&&total<=2400,"invalid segment frame count");
  std::array<GridInput,4> inputs;
  int panels=0;
  for(auto &input:inputs) {
    input.read_plan(plan,total);
    panels+=input.type=='p';
  }
  check(panels==1,"grid requires exactly one telemetry panel");
  auto start=std::chrono::steady_clock::now();
  write_progress(progress_path,0,false);
  int result=encode_frames(bitrate,[&](VisionBuf *buffer,int frame){
    if(frame==total) {
      for(auto &input:inputs)input.verify();
      return false;
    }
    for(size_t i=0;i<inputs.size();++i) {
      inputs[i].advance(frame);
      inputs[i].copy_to(buffer,i);
    }
    if(frame%20==0)write_progress(progress_path,frame,false);
    return true;
  });
  write_progress(progress_path,total,true);
  double seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
  fprintf(stderr,"Native grid: %d frames in %.3f seconds\n",total,seconds);
  return result;
}

int main(int argc,char **argv) {
  // Larger stdio writes reduce syscall overhead on the local decoder pipes.
  setvbuf(stdout,nullptr,_IOFBF,1024*1024);
  try {
    if(argc==4&&strcmp(argv[1],"decode")==0)return decode(argv[2],atoi(argv[3]));
    if(argc==5&&strcmp(argv[1],"encode")==0) {
      output_width=atoi(argv[3]);
      output_height=atoi(argv[4]);
      check((output_width==W&&output_height==H)||(output_width==2*W&&output_height==2*H),"unsupported dimensions");
      return encode(atoi(argv[2]));
    }
    if(argc==5&&strcmp(argv[1],"grid")==0)return encode_grid(atoi(argv[2]),argv[3],argv[4]);
    return 1;
  } catch(const std::exception &e) {
    fprintf(stderr,"%s\n",e.what());
    return 2;
  }
}
