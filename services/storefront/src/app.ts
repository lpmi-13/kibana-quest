import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { Counter, Registry } from 'prom-client';

const PAGE = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Northwind Parts</title></head>
<body><h1>Northwind Parts</h1><p>Small parts, shipped quickly.</p></body></html>
`;
const CHECKOUT = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Checkout</title></head>
<body><h1>Checkout</h1><p>Review your order before placing it.</p></body></html>
`;

export function createApp(registry: Registry = new Registry()): Server {
  const requests = new Counter({
    name: 'http_requests_total',
    help: 'Requests served',
    labelNames: ['route', 'status'] as const,
    registers: [registry],
  });

  const send = (
    response: ServerResponse,
    route: string,
    status: number,
    contentType: string,
    body: string,
  ): void => {
    requests.inc({ route, status: String(status) });
    response.writeHead(status, { 'Content-Type': contentType });
    response.end(body);
  };

  const handle = async (request: IncomingMessage, response: ServerResponse): Promise<void> => {
    const path = new URL(request.url ?? '/', 'http://storefront').pathname;
    if (request.method !== 'GET') {
      send(response, 'other', 405, 'text/plain', 'method not allowed\n');
    } else if (path === '/') {
      send(response, '/', 200, 'text/html; charset=utf-8', PAGE);
    } else if (path === '/checkout' || path === '/cart/checkout') {
      if (['1', '2'].includes(process.env.BAD_RELEASE ?? '') && path === process.env.BAD_PATH) {
        if (process.env.BAD_RELEASE === '2') {
          await new Promise((resolve) => setTimeout(resolve, 6000));
        }
        send(response, path, 503, 'text/plain', 'checkout unavailable\n');
      } else {
        send(response, path, 200, 'text/html; charset=utf-8', CHECKOUT);
      }
    } else if (path === '/healthz') {
      // Process liveness only.
      send(response, '/healthz', 200, 'application/json', '{"status":"ok"}');
    } else if (path === '/metrics') {
      const body = await registry.metrics();
      response.writeHead(200, { 'Content-Type': registry.contentType });
      response.end(body);
    } else {
      send(response, 'other', 404, 'text/plain', 'not found\n');
    }
  };

  return createServer((request, response) => {
    const started = process.hrtime.bigint();
    response.on('finish', () => {
      const path = new URL(request.url ?? '/', 'http://storefront').pathname;
      if (path === '/healthz' || path === '/metrics') return;
      console.log(JSON.stringify({
        'service.name': 'storefront',
        'service.version': process.env.SERVICE_VERSION ?? '1.0.0',
        'url.path': path,
        'http.request.method': request.method,
        'http.response.status_code': response.statusCode,
        'event.outcome': response.statusCode >= 400 ? 'failure' : 'success',
        'event.duration': Number(process.hrtime.bigint() - started),
        'client.application.name': request.headers['x-client-application'] ?? '',
        'trace.id': request.headers['x-trace-id'] ?? '',
        message: `${request.method} ${path} ${response.statusCode}`,
      }));
    });
    handle(request, response).catch((error: unknown) => {
      console.error(`${request.method} ${request.url} failed:`, error);
      if (!response.headersSent) response.writeHead(500);
      response.end();
    });
  });
}
