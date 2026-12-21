import { afterEach, describe, expect, it, vi } from 'vitest'

import { createRun, getRun, pauseRun } from '../api/client'
import { connectRunEvents } from '../api/eventStream'
import type { AgentEvent, ConversationMessage, RunFinishedPayload, RunResponse, SessionResponse, ToolView } from '../types/api'
import { appendTextDelta, finishAssistantMessages, restoreConversation, terminalStatus, updateTools, useRunStore } from './runStore'

vi.mock('../api/client', () => ({ createRun: vi.fn(), getRun: vi.fn(), pauseRun: vi.fn() }))
vi.mock('../api/eventStream', () => ({ connectRunEvents: vi.fn() }))

/** 构造只关注类型和 payload 的最小 AgentEvent。 */
function event(type: AgentEvent['type'], payload: Record<string, unknown>): AgentEvent {
  return {
    sequence: 1,
    type,
    created_at: '2026-08-31T22:00:00+08:00',
    run_id: 'run_test',
    payload,
  }
}

describe('Run Store 事件投影', () => {
  it('同一 Run 的纠偏前后响应按 responseId 隔离，迟到文本仍回到旧草稿', () => {
    const before = appendTextDelta([], 'run_1', '旧草稿', 'response_old')
    const after = appendTextDelta(before, 'run_1', '新回答', 'response_new')
    const late = appendTextDelta(after, 'run_1', '末尾', 'response_old')
    expect(late.map((message) => message.content)).toEqual(['旧草稿末尾', '新回答'])
  })
  it('旧响应不能占用新 Query 的空回复位置', () => {
    const before = appendTextDelta([], 'run_1', '旧草稿', 'response_old')
    const pending = [...before, { ...before[0], id: 'pending', content: '', responseId: undefined }]
    const late = appendTextDelta(pending, 'run_1', '末尾', 'response_old')
    expect(late.map((message) => message.content)).toEqual(['旧草稿末尾', ''])
  })
  it('把多个 Run 的文本保存在同一 Session 对话时间线中', () => {
    const firstRun = appendTextDelta([], 'run_1', '第一轮回答')
    const secondRun = appendTextDelta(firstRun, 'run_2', '第二轮回答')
    expect(secondRun.map((message) => message.content)).toEqual([
      '第一轮回答',
      '第二轮回答',
    ])
  })

  it('根据 call_id 把工具开始和完成收敛到同一条记录', () => {
    const started = updateTools([], event('tool_started', {
      call_id: 'call_1',
      tool_name: 'read_file',
      description: '读取配置文件',
    }))
    const finished = updateTools(started, event('tool_finished', {
      call_id: 'call_1',
      tool_name: 'read_file',
      status: 'success',
    }))
    expect(finished).toEqual<ToolView[]>([{
      callId: 'call_1',
      toolName: 'read_file',
      description: '读取配置文件',
      status: 'success',
    }])
  })

  it.each([
    ['interrupted', 'paused'],
    ['cancelled', 'cancelled'],
    ['failed', 'failed'],
    ['completed', 'completed'],
    ['blocked', 'blocked'],
    ['incomplete', 'incomplete'],
    ['limit_reached', 'limit_reached'],
  ])('把 Agent 终态 %s 映射为 Web 状态 %s', (agentStatus, webStatus) => {
    const payload: RunFinishedPayload = {
      result: {
        output_text: '',
        elapsed_seconds: 1,
        stop_reason: null,
        status: agentStatus,
      },
    }
    expect(terminalStatus(payload)).toBe(webStatus)
  })

  it('将暂停状态写回对应 Assistant 消息并结束加载态', () => {
    const messages: ConversationMessage[] = [{
      id: 'assistant_1',
      role: 'assistant',
      content: '',
      runId: 'run_1',
      createdAt: '2026-09-01T15:00:00+08:00',
      streaming: true,
    }]
    expect(finishAssistantMessages(messages, 'run_1', 'paused', 'user_pause')).toEqual([{
      ...messages[0],
      streaming: false,
      terminalStatus: 'paused',
      stopReason: 'user_pause',
    }])
  })

  it('把 Session Transcript 历史恢复为稳定的前端消息', () => {
    const session = {
      session_id: 'session_1',
      workdir: '/workspace',
      permission_mode: 'default',
      active_run_id: null,
      recent_run_ids: [],
      plan: null,
      messages: [{
        sequence: 7,
        role: 'assistant',
        content: '历史回答',
        created_at: '2026-09-01T10:00:00+08:00',
      }],
    } satisfies SessionResponse
    expect(restoreConversation(session)).toEqual([{
      id: 'history_7',
      role: 'assistant',
      content: '历史回答',
      runId: null,
      createdAt: '2026-09-01T10:00:00+08:00',
      streaming: false,
    }])
  })
})

describe('SSE 重连时核对 Run 终态', () => {
  const run: RunResponse = {
    run_id: 'run_test', session_id: 'session_1', status: 'running',
    created_at: '2026-08-31T22:00:00+08:00', finished_at: null, error: null,
  }
  const completed: RunResponse = { ...run, status: 'completed', finished_at: '2026-08-31T22:01:00+08:00' }

  async function startRun() {
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: vi.fn() })
    useRunStore.setState({
      session: {
        session_id: run.session_id, workdir: '/', permission_mode: 'default',
        active_run_id: null, recent_run_ids: [], plan: null, messages: [],
      },
    })
    const disconnect = vi.fn()
    vi.mocked(createRun).mockResolvedValueOnce(run)
    vi.mocked(connectRunEvents).mockReturnValueOnce(disconnect)
    await useRunStore.getState().submitQuery('执行工具')
    const handlers = vi.mocked(connectRunEvents).mock.lastCall![1]
    handlers.onConnectionChange('connected')
    return { ...handlers, disconnect }
  }

  afterEach(() => {
    useRunStore.setState(useRunStore.getInitialState(), true)
    vi.unstubAllGlobals()
    vi.resetAllMocks()
  })

  it('正常结束后关闭连接，保留已完成计划、事件和纠偏前的草稿', async () => {
    const stream = await startRun()
    const plan = { status: 'completed', steps: [], revision: 2 }
    stream.onEvent(event('text_delta', { delta: '草稿', responseId: 'old' }))
    stream.onEvent({ ...event('steering_applied', {}), sequence: 2 })
    stream.onEvent({ ...event('text_delta', { delta: '完成', responseId: 'new' }), sequence: 3 })
    stream.onEvent({ ...event('plan_updated', { plan }), sequence: 4 })
    const { events } = useRunStore.getState()
    expect(getRun).not.toHaveBeenCalled()
    vi.mocked(getRun).mockResolvedValueOnce(completed)
    await stream.onConnectionChange('reconnecting')

    expect(getRun).toHaveBeenCalledWith(run.run_id)
    expect(stream.disconnect).toHaveBeenCalledTimes(1)
    expect(useRunStore.getState()).toMatchObject({
      run: completed, connectionStatus: 'closed', plan, events,
      messages: [
        { role: 'user' },
        { content: '草稿', streaming: false, terminalStatus: 'incomplete', stopReason: 'steered' },
        { content: '完成', streaming: false, terminalStatus: 'completed' },
      ],
    })
  })

  it.each(['pending', 'running'] as const)('后端仍为 %s 时继续重连', async (status) => {
    const stream = await startRun()
    vi.mocked(getRun).mockResolvedValueOnce({ ...run, status })
    await stream.onConnectionChange('reconnecting')
    expect(stream.disconnect).not.toHaveBeenCalled()
    expect(useRunStore.getState().connectionStatus).toBe('reconnecting')
    expect(useRunStore.getState().messages[1].streaming).toBe(true)
  })

  it('查询失败不打断重连，下一次断开仍能确认暂停', async () => {
    const stream = await startRun()
    await useRunStore.getState().requestPause()
    expect(pauseRun).toHaveBeenCalledWith(run.run_id)
    vi.mocked(getRun).mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ ...completed, status: 'paused' })
    await stream.onConnectionChange('reconnecting')
    expect(stream.disconnect).not.toHaveBeenCalled()
    expect(useRunStore.getState().controlPending).toBe('pause')
    stream.onConnectionChange('connected')
    await stream.onConnectionChange('reconnecting')
    expect(useRunStore.getState()).toMatchObject({
      connectionStatus: 'closed', controlPending: null, run: { status: 'paused' },
    })
    expect(useRunStore.getState().messages[1].stopReason).toBe('user_pause')
  })

  it.each([{ run_id: 'other' }, { session_id: 'other' }])('忽略身份不匹配的终态 %o', async (ids) => {
    const stream = await startRun()
    vi.mocked(getRun).mockResolvedValueOnce({ ...completed, ...ids })
    await stream.onConnectionChange('reconnecting')
    expect(stream.disconnect).not.toHaveBeenCalled()
    expect(useRunStore.getState()).toMatchObject({ run, connectionStatus: 'reconnecting' })
  })

  it('旧 Run 查询返回时不能关闭新 Run 的连接', async () => {
    const stream = await startRun()
    let resolveRun!: (response: RunResponse) => void
    vi.mocked(getRun).mockReturnValueOnce(new Promise((resolve) => { resolveRun = resolve }))
    const pending = stream.onConnectionChange('reconnecting')
    await useRunStore.getState().requestPause()
    const next = { ...run, run_id: 'run_next' }
    const disconnectNext = vi.fn()
    vi.mocked(createRun).mockResolvedValueOnce(next)
    vi.mocked(connectRunEvents).mockReturnValueOnce(disconnectNext)
    await useRunStore.getState().resumeRun()
    resolveRun(completed)
    await pending
    expect(disconnectNext).not.toHaveBeenCalled()
    expect(useRunStore.getState().run).toEqual(next)
  })

  it('同一 Run 已恢复连接时忽略断线期间发起的查询', async () => {
    const stream = await startRun()
    vi.mocked(getRun).mockResolvedValueOnce(completed)
    const pending = stream.onConnectionChange('reconnecting')
    stream.onConnectionChange('connected')
    await pending
    expect(stream.disconnect).not.toHaveBeenCalled()
    expect(useRunStore.getState()).toMatchObject({ run, connectionStatus: 'connected' })
  })
})
