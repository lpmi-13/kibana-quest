import { createApp } from './app.js';

const port = Number(process.env.LISTEN_PORT ?? 8000);
const server = createApp();

server.listen(port, () => {
  console.log(`storefront listening on ${port}, replica ${process.env.HOSTNAME ?? 'unknown'}`);
});

const stop = (): void => {
  server.close(() => process.exit(0));
  // Idle keep-alive connections would otherwise hold the process open.
  server.closeIdleConnections();
};
process.on('SIGTERM', stop);
process.on('SIGINT', stop);
