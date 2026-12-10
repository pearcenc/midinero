import { expect, test } from './test'

test('both API contexts reject an off-target URL before returning a transport promise', async ({
  page,
  request,
}) => {
  // Port 1 and GET keep even a broken guard from mutating an application.
  const wrongTarget = 'http://127.0.0.1:1/api/accounts'
  expect(() => request.get(wrongTarget)).toThrow('off-target')
  expect(() => page.request.get(wrongTarget)).toThrow('off-target')
})
