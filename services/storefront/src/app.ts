import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { context, propagation, trace, SpanKind, SpanStatusCode } from '@opentelemetry/api';
import { Counter, Registry } from 'prom-client';

const PAGE = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Northwind Parts</title></head>
<body><h1>Northwind Parts</h1><p>Small parts, shipped quickly.</p></body></html>
`;
const CHECKOUT = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Checkout</title></head>
<body><h1>Checkout</h1><p>Review your order before placing it.</p></body></html>
`;

export function createApp(
  registry: Registry = new Registry(),
  catalogUrl = process.env.CATALOG_URL,
  paymentUrl = process.env.PAYMENT_URL,
  paymentRegion = process.env.PAYMENT_REGION ?? 'east',
  paymentRetries = Number(process.env.PAYMENT_RETRIES ?? '3'),
): Server {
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

  const checkoutAvailable = async (request: IncomingMessage): Promise<boolean> => {
    if (!catalogUrl) return true;
    const parent = context.active();
    const span = trace.getTracer('storefront').startSpan('GET catalog checkout availability', {
      kind: SpanKind.CLIENT,
      attributes: { 'http.request.method': 'GET', 'url.path': '/checkout-availability' },
    }, parent);
    const headers: Record<string, string> = {};
    propagation.inject(trace.setSpan(parent, span), headers);
    const client = request.headers['x-client-application'];
    if (typeof client === 'string') headers['X-Client-Application'] = client;
    try {
      const response = await fetch(`${catalogUrl}/checkout-availability`, {
        headers, signal: AbortSignal.timeout(2000),
      });
      span.setAttribute('http.response.status_code', response.status);
      if (!response.ok) {
        span.setStatus({ code: SpanStatusCode.ERROR, message: `catalog returned ${response.status}` });
        return false;
      }
      const body: unknown = await response.json();
      return typeof body === 'object' && body !== null && 'available' in body && body.available === true;
    } catch (error) {
      span.recordException(error instanceof Error ? error : String(error));
      span.setStatus({ code: SpanStatusCode.ERROR });
      return false;
    } finally {
      span.end();
    }
  };

  const paymentAvailable = async (request: IncomingMessage): Promise<boolean> => {
    if (!paymentUrl) return true;
    if (!['east', 'west'].includes(paymentRegion) || !Number.isInteger(paymentRetries)
        || paymentRetries < 1 || paymentRetries > 3) return false;
    const parent = context.active();
    for (let attempt = 1; attempt <= paymentRetries; attempt += 1) {
      const span = trace.getTracer('storefront').startSpan(
        `GET payment ${paymentRegion} availability`, {
          kind: SpanKind.CLIENT,
          attributes: {
            'http.request.method': 'GET', 'url.path': `/${paymentRegion}/authorize`,
            'server.address': 'checkout-provider', 'payment.region': paymentRegion,
            'payment.attempt': attempt,
          },
        }, parent,
      );
      const headers: Record<string, string> = { 'X-Checkout-Attempt': String(attempt) };
      propagation.inject(trace.setSpan(parent, span), headers);
      const client = request.headers['x-client-application'];
      if (typeof client === 'string') headers['X-Client-Application'] = client;
      const started = process.hrtime.bigint();
      let status = 0;
      try {
        const response = await fetch(`${paymentUrl}/${paymentRegion}/authorize`, {
          headers, signal: AbortSignal.timeout(1500),
        });
        status = response.status;
        span.setAttribute('http.response.status_code', response.status);
        if (!response.ok) {
          span.setStatus({ code: SpanStatusCode.ERROR, message: `provider returned ${response.status}` });
          continue;
        }
        const body: unknown = await response.json();
        if (typeof body === 'object' && body !== null && 'available' in body && body.available === true) {
          return true;
        }
        span.setStatus({ code: SpanStatusCode.ERROR, message: 'provider had no availability' });
      } catch (error) {
        span.recordException(error instanceof Error ? error : String(error));
        span.setStatus({ code: SpanStatusCode.ERROR });
      } finally {
        console.log(JSON.stringify({
          'service.name': 'storefront',
          'service.version': process.env.SERVICE_VERSION ?? '1.0.0',
          'url.path': `/${paymentRegion}/authorize`,
          'http.request.method': 'GET',
          'http.response.status_code': status,
          'event.outcome': status === 200 ? 'success' : 'failure',
          'event.duration': Number(process.hrtime.bigint() - started),
          'payment.region': paymentRegion,
          'payment.attempt': attempt,
          'client.application.name': client ?? '',
          'trace.id': span.spanContext().traceId,
          message: `provider ${paymentRegion} attempt ${attempt} returned ${status}`,
        }));
        span.end();
      }
    }
    return false;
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
      } else if (await checkoutAvailable(request) && await paymentAvailable(request)) {
        send(response, path, 200, 'text/html; charset=utf-8', CHECKOUT);
      } else {
        send(response, path, 503, 'text/plain', 'checkout unavailable\n');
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
    const path = new URL(request.url ?? '/', 'http://storefront').pathname;
    const traced = path !== '/healthz' && path !== '/metrics';
    const parent = propagation.extract(context.active(), request.headers);
    const span = traced ? trace.getTracer('storefront').startSpan(
      `${request.method ?? 'GET'} ${path}`,
      { kind: SpanKind.SERVER, attributes: { 'http.request.method': request.method ?? 'GET', 'url.path': path } },
      parent,
    ) : undefined;
    response.on('finish', () => {
      if (!traced) return;
      span?.setAttribute('http.response.status_code', response.statusCode);
      if (response.statusCode >= 500) span?.setStatus({ code: SpanStatusCode.ERROR });
      console.log(JSON.stringify({
        'service.name': 'storefront',
        'service.version': process.env.SERVICE_VERSION ?? '1.0.0',
        'url.path': path,
        'http.request.method': request.method,
        'http.response.status_code': response.statusCode,
        'event.outcome': response.statusCode >= 400 ? 'failure' : 'success',
        'event.duration': Number(process.hrtime.bigint() - started),
        'client.application.name': request.headers['x-client-application'] ?? '',
        'trace.id': span?.spanContext().traceId ?? request.headers['x-trace-id'] ?? '',
        message: `${request.method} ${path} ${response.statusCode}`,
      }));
      span?.end();
    });
    const requestContext = span ? trace.setSpan(parent, span) : parent;
    context.with(requestContext, () => handle(request, response).catch((error: unknown) => {
      span?.recordException(error instanceof Error ? error : String(error));
      span?.setStatus({ code: SpanStatusCode.ERROR });
      console.error(`${request.method} ${request.url} failed:`, error);
      if (!response.headersSent) response.writeHead(500);
      response.end();
    }));
  });
}
