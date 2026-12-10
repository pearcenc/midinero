import { expect, test } from './test'

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'

/** Synthetic CSV: no names, addresses or account numbers. */
const CSV = 'merchant,amount\nCoffee Cart,4.50\nBook Barn,12.00\n'

/**
 * There is no model in the e2e backend, so the reply stream is stubbed. The
 * stub records the user's turn through test-support exactly as the send
 * endpoint would, so the reload reads the chip back from the real API (#0414).
 */
test('a dropped file is sent with the message and its chip survives a reload', async ({
  page,
  request,
}) => {
  const { session_id: sessionId } = await (
    await request.post(`${API}/test-support/chat-session`, {
      data: { title: 'Uploads' },
    })
  ).json()
  await page.route(`**/api/chat/sessions/${sessionId}/messages`, async (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    const body = route.request().postDataJSON() as {
      content: string
      upload_ids: number[]
    }
    const recorded = await request.post(`${API}/test-support/chat-user-message`, {
      data: { session_id: sessionId, ...body },
    })
    expect(recorded.ok()).toBe(true)
    await route.fulfill({
      contentType: 'text/event-stream',
      body: `data: ${JSON.stringify({ type: 'done', message_id: 1000, content: 'Got it.' })}\n\n`,
    })
  })

  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${sessionId}`).click()

  // Drop the file on the chat panel, as a user dragging from the desktop would.
  const dataTransfer = await page.evaluateHandle((csv) => {
    const transfer = new DataTransfer()
    transfer.items.add(new File([csv], '../purchases.csv', { type: 'text/csv' }))
    return transfer
  }, CSV)
  const panel = page.getByTestId('chat-panel')
  await panel.dispatchEvent('dragover', { dataTransfer })
  await panel.dispatchEvent('drop', { dataTransfer })

  const pending = page.getByTestId('chat-attachments').getByTestId('upload-chip')
  await expect(pending).toHaveAttribute('data-status', 'ready')
  await expect(pending.getByTestId('upload-chip-name')).toHaveText('purchases.csv')

  await page.getByTestId('chat-input').fill('Total by merchant?')
  await page.getByTestId('chat-send').click()
  await expect(page.getByTestId('chat-attachments')).toHaveCount(0)
  await expect(page.getByTestId('chat-message-assistant').last()).toContainText(
    'Got it.',
  )

  await page.reload()
  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${sessionId}`).click()
  const sent = page
    .getByTestId('chat-message-user')
    .getByTestId('chat-message-uploads')
    .getByTestId('upload-chip')
  await expect(sent).toHaveAttribute('data-status', 'sent')
  await expect(sent.getByTestId('upload-chip-name')).toHaveText('purchases.csv')
})

test('a statement dropped into the chat opens the reviewed import and commits', async ({
  page,
  request,
}) => {
  const { session_id: sessionId } = await (
    await request.post(`${API}/test-support/chat-session`, {
      data: { title: 'Statement' },
    })
  ).json()
  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${sessionId}`).click()

  // A renamed statement is still recognised from its content.
  await page.getByTestId('chat-file-input').setInputFiles({
    name: 'march.txt',
    mimeType: 'text/plain',
    buffer: (await import('node:fs')).readFileSync(
      '../backend/tests/fixtures/bank_verbose.qfx',
    ),
  })
  const chip = page.getByTestId('chat-attachments').getByTestId('upload-chip')
  await expect(chip).toHaveAttribute('data-status', 'ready')
  await chip.getByTestId('upload-chip-import').click()

  await expect(page).toHaveURL(/\/import\?session=\d+&upload=\d+/)
  await expect(page.getByTestId('chat-upload-source')).toContainText('march.txt')
  await expect(page.getByTestId('preview')).toBeVisible()
  await expect(page.getByTestId('repeat-warning')).toHaveCount(0)
  await page.getByTestId('create-new-toggle').check()
  await page.getByTestId('new-account-name').fill('From chat')
  await page.getByTestId('commit-button').click()
  await expect(page).toHaveURL(/\/accounts\/\d+/)
})
