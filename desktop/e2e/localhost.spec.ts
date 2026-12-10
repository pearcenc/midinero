import { expect, test } from '@playwright/test'
import {
  desktopRequestAllowed,
  desktopRequestHeaders,
  TOKEN_HEADER,
} from '../src/localhost.js'

const access = {
  origin: 'http://127.0.0.1:51234',
  windowId: 7,
  token: 'synthetic-token',
}
const request = {
  url: `${access.origin}/api/accounts`,
  method: 'GET',
  resourceType: 'xhr',
  webContentsId: 7,
  frame: { parent: null, url: `${access.origin}/accounts` },
  requestHeaders: {},
}

test('only the trusted window receives the credential, including initial navigation', () => {
  expect(desktopRequestHeaders(request, access)[TOKEN_HEADER]).toBe(access.token)
  expect(
    desktopRequestHeaders(
      { ...request, frame: null, resourceType: 'mainFrame' },
      access,
    )[TOKEN_HEADER],
  ).toBe(access.token)
  for (const change of [
    { webContentsId: 8 },
    { frame: null },
    { frame: { parent: {}, url: `${access.origin}/report` } },
    { frame: { parent: null, url: 'https://example.com/' } },
    { url: 'https://example.com/' },
    { url: 'http://127.0.0.1:51235/api/accounts' },
  ]) {
    expect(
      desktopRequestHeaders({ ...request, ...change }, access)[TOKEN_HEADER],
    ).toBeUndefined()
  }
})

test('redirects to another origin never carry an existing token', () => {
  const headers = desktopRequestHeaders(
    {
      ...request,
      url: 'https://example.com/',
      requestHeaders: { 'x-midinero-desktop-token': access.token },
    },
    access,
  )
  expect(Object.keys(headers)).toHaveLength(0)
})

test('report frames can load their document and bundled runtime, but cannot call APIs', () => {
  const frame = {
    parent: {},
    url: `${access.origin}/api/chat/sessions/s/report/revisions/1/frame`,
  }
  for (const path of [
    '/report-runtime/chart.js',
    '/api/chat/sessions/s/report/revisions/1/frame',
  ]) {
    expect(
      desktopRequestHeaders(
        { ...request, frame, url: `${access.origin}${path}` },
        access,
      )[TOKEN_HEADER],
    ).toBe(access.token)
  }
  expect(
    desktopRequestHeaders({ ...request, frame }, access)[TOKEN_HEADER],
  ).toBeUndefined()
  expect(
    desktopRequestHeaders(
      {
        ...request,
        frame,
        method: 'POST',
        url: `${access.origin}/report-runtime/chart.js`,
      },
      access,
    )[TOKEN_HEADER],
  ).toBeUndefined()
})

test('the window reaches only its backend, never a host its content names (#0443)', () => {
  for (const url of [
    `${access.origin}/api/accounts`,
    `${access.origin}/assets/index.js`,
    'data:text/html,failure',
    `blob:${access.origin}/0b1c`,
  ]) {
    expect(desktopRequestAllowed({ url }, access.origin), url).toBe(true)
  }
  for (const url of [
    'https://evil.example/p?balance=1234',
    'http://127.0.0.1:51235/api/accounts',
    'http://localhost:51234/api/accounts',
    'file:///etc/passwd',
    'ws://127.0.0.1:51234/',
    'not a url',
  ]) {
    expect(desktopRequestAllowed({ url }, access.origin), url).toBe(false)
  }
  expect(desktopRequestAllowed({ url: `${access.origin}/` }, '')).toBe(false)
})
