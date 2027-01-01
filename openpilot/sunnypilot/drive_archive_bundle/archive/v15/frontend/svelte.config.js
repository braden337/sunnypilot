import node from '@sveltejs/adapter-node';
import staticAdapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

export default {
  preprocess: vitePreprocess(),
  kit: {
    adapter: process.env.COMMA_ARCHIVE_NODE_BUILD === '1'
      ? node({ out: 'build-node' })
      : staticAdapter({ fallback: 'index.html' })
  }
};
