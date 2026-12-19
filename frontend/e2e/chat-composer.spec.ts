import { expect, test } from './test'

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'

test('the chat composer expands, scrolls, and supports multiline keyboard entry', async ({
  page,
  request,
}) => {
  const { session_id: sessionId } = await (
    await request.post(`${API}/test-support/chat-session`, {
      data: { title: 'Composer' },
    })
  ).json()
  const reply = Promise.withResolvers<void>()
  await page.route(`**/api/chat/sessions/${sessionId}/messages`, async (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    expect(route.request().postDataJSON()).toMatchObject({
      content: 'Compare groceries\nwith last month.',
    })
    await reply.promise
    const done = { type: 'done', message_id: 1000, content: 'Got it.' }
    await route.fulfill({
      contentType: 'text/event-stream',
      body: `data: ${JSON.stringify(done)}\n\n`,
    })
  })

  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${sessionId}`).click()
  const composer = page.getByRole('textbox', { name: 'Message' })
  await expect(composer).toBeEnabled()
  await page.getByTestId('chat-panel-container').evaluate(async (panel) => {
    await Promise.all(panel.getAnimations().map((animation) => animation.finished))
  })
  const height = () => composer.evaluate((field) => field.offsetHeight)
  const initialHeight = await height()

  await composer.fill('Compare groceries')
  await composer.press('Shift+Enter')
  await composer.pressSequentially('with last month.')
  const prompt = 'Compare groceries\nwith last month.'
  await expect(composer).toHaveValue(prompt)
  const multilineHeight = await height()
  expect(multilineHeight).toBeGreaterThan(initialHeight)

  await composer.fill('Compare these totals\n'.repeat(24))
  expect(await height()).toBeGreaterThan(multilineHeight)
  expect(await composer.evaluate((field) => field.scrollHeight)).toBeGreaterThan(
    await height(),
  )
  await composer.fill(prompt)
  expect(await height()).toBe(multilineHeight)

  await composer.dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await expect(composer).toHaveValue(prompt)
  await composer.press('Enter')
  await expect(page.getByTestId('streaming')).toBeVisible()
  await expect(composer).toBeFocused()
  await expect(composer).toHaveValue('')
  expect(await height()).toBe(initialHeight)

  await composer.fill('Now show dining.')
  await composer.press('Enter')
  await expect(composer).toHaveValue('Now show dining.')
  reply.resolve()
  await expect(page.getByTestId('chat-send')).toBeEnabled()
  await expect(composer).toHaveValue('Now show dining.')
})
