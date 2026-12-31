import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query';
import { createPinia } from 'pinia';
import { createApp } from 'vue';
import App from '@/App.vue';
import { ApiError } from '@/api/client';
import { launchToken, router } from '@/router';
import { useAuthStore } from '@/stores/auth';
import '@/theme/tokens.css';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      // Client errors (bad input, not found, needs a token) are not worth retrying.
      retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
    },
  },
});

const pinia = createPinia();
if (launchToken !== null) useAuthStore(pinia).setToken(launchToken);
createApp(App).use(pinia).use(router).use(VueQueryPlugin, { queryClient }).mount('#app');
