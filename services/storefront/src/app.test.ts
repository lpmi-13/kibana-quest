import assert from 'node:assert/strict';
import type { AddressInfo } from 'node:net';
import { createServer, type Server } from 'node:http';
import { after, before, test } from 'node:test';
import { Registry } from 'prom-client';
import { createApp } from './app.js';

let server: Server;
let base: string;

before(async () => {
  server = createApp();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

after(async () => {
  server.closeAllConnections();
  await new Promise((resolve) => server.close(resolve));
});

test('the page has the heading the evaluator looks for', async () => {
  const response = await fetch(`${base}/`);
  assert.equal(response.status, 200);
  assert.match(response.headers.get('content-type') ?? '', /text\/html/);
  assert.match(await response.text(), /<h1>Northwind Parts<\/h1>/);
});

test('both checkout paths work in the healthy release', async () => {
  for (const path of ['/checkout', '/cart/checkout']) {
    const response = await fetch(`${base}${path}`);
    assert.equal(response.status, 200);
    assert.match(await response.text(), /<h1>Checkout<\/h1>/);
  }
});

test('the bad release affects only its chosen checkout path', async () => {
  process.env.BAD_RELEASE = '1';
  process.env.BAD_PATH = '/cart/checkout';
  try {
    assert.equal((await fetch(`${base}/cart/checkout`)).status, 503);
    assert.equal((await fetch(`${base}/checkout`)).status, 200);
    assert.equal((await fetch(`${base}/`)).status, 200);
  } finally {
    delete process.env.BAD_RELEASE;
    delete process.env.BAD_PATH;
  }
});

test('checkout follows catalog availability while browsing still works', async () => {
  let available = true;
  const catalog = createServer((_request, response) => {
    response.writeHead(available ? 200 : 500, { 'Content-Type': 'application/json' });
    response.end(available ? '{"available":true}' : '{"error":"bad stock setting"}');
  });
  await new Promise<void>((resolve) => catalog.listen(0, '127.0.0.1', resolve));
  const catalogUrl = `http://127.0.0.1:${(catalog.address() as AddressInfo).port}`;
  const dependent = createApp(new Registry(), catalogUrl);
  await new Promise<void>((resolve) => dependent.listen(0, '127.0.0.1', resolve));
  const url = `http://127.0.0.1:${(dependent.address() as AddressInfo).port}`;
  try {
    assert.equal((await fetch(`${url}/checkout`)).status, 200);
    available = false;
    assert.equal((await fetch(`${url}/checkout`)).status, 503);
    assert.equal((await fetch(`${url}/`)).status, 200);
  } finally {
    dependent.closeAllConnections();
    catalog.closeAllConnections();
    await Promise.all([
      new Promise((resolve) => dependent.close(resolve)),
      new Promise((resolve) => catalog.close(resolve)),
    ]);
  }
});

test('slow provider retries stay visible and switching regions recovers checkout', async () => {
  const seen: string[] = [];
  const provider = createServer((request, response) => {
    const region = request.url?.split('/')[1] ?? '';
    const attempt = Number(request.headers['x-checkout-attempt']);
    seen.push(`${region}:${attempt}`);
    const status = region === 'east' && attempt < 3 ? 503 : 200;
    response.writeHead(status, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify({ available: status === 200 }));
  });
  await new Promise<void>((resolve) => provider.listen(0, '127.0.0.1', resolve));
  const providerUrl = `http://127.0.0.1:${(provider.address() as AddressInfo).port}`;
  const apps: [Server, Server, Server] = [
    createApp(new Registry(), undefined, providerUrl, 'east', 3),
    createApp(new Registry(), undefined, providerUrl, 'east', 1),
    createApp(new Registry(), undefined, providerUrl, 'west', 3),
  ];
  try {
    for (const app of apps) await new Promise<void>((resolve) => app.listen(0, '127.0.0.1', resolve));
    const url = (app: Server): string => `http://127.0.0.1:${(app.address() as AddressInfo).port}`;
    assert.equal((await fetch(`${url(apps[0])}/checkout`)).status, 200);
    assert.deepEqual(seen, ['east:1', 'east:2', 'east:3']);
    seen.length = 0;
    assert.equal((await fetch(`${url(apps[1])}/checkout`)).status, 503);
    assert.deepEqual(seen, ['east:1']);
    seen.length = 0;
    assert.equal((await fetch(`${url(apps[2])}/checkout`)).status, 200);
    assert.deepEqual(seen, ['west:1']);
  } finally {
    for (const app of apps) app.closeAllConnections();
    provider.closeAllConnections();
    await Promise.all([...apps, provider].map((app) => new Promise((resolve) => app.close(resolve))));
  }
});

test('health reports the process', async () => {
  const response = await fetch(`${base}/healthz`);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: 'ok' });
});

test('other paths and methods are refused', async () => {
  assert.equal((await fetch(`${base}/nothing`)).status, 404);
  assert.equal((await fetch(`${base}/`, { method: 'POST' })).status, 405);
});

test('metrics count responses by route and status', async () => {
  await fetch(`${base}/`);
  await fetch(`${base}/nothing`);
  const text = await (await fetch(`${base}/metrics`)).text();
  assert.match(text, /http_requests_total\{route="\/",status="200"\} \d+/);
  assert.match(text, /http_requests_total\{route="other",status="404"\} \d+/);
});
