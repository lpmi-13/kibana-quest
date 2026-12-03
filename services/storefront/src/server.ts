import { createApp } from './app.js';
import { NodeSDK } from '@opentelemetry/sdk-node';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto';

const endpoint = process.env.OTEL_EXPORTER_OTLP_ENDPOINT;
const sdk = endpoint ? new NodeSDK({
  serviceName: 'storefront',
  traceExporter: new OTLPTraceExporter({ url: `${endpoint.replace(/\/$/, '')}/v1/traces` }),
}) : undefined;
sdk?.start();

const port = Number(process.env.LISTEN_PORT ?? 8000);
const server = createApp();

server.listen(port, () => {
  console.log(`storefront listening on ${port}, replica ${process.env.HOSTNAME ?? 'unknown'}`);
});

const stop = (): void => {
  server.close(() => {
    if (sdk) {
      void sdk.shutdown().finally(() => process.exit(0));
    } else {
      process.exit(0);
    }
  });
  // Idle keep-alive connections would otherwise hold the process open.
  server.closeIdleConnections();
};
process.on('SIGTERM', stop);
process.on('SIGINT', stop);
