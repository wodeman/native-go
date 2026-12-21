import { afterEach, expect, it, vi } from 'vitest'

import { decidePermission } from './client'

afterEach(() => {
  vi.unstubAllGlobals()
})

it.each(['allow', 'deny'] as const)('审批 %s 重试时沿用同一 response_id', async (decision) => {
  const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => Response.json({}))
  vi.stubGlobal('fetch', fetchMock)

  await decidePermission('run_1', 'req_1', decision)
  await decidePermission('run_1', 'req_1', decision)

  const bodies = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)))
  const expected = { decision, response_id: `req_1:${decision}` }
  expect(bodies).toEqual([expected, expected])
})
