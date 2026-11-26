import type { BadgeProps } from '../../app/ui/Badge'
import { ApiError } from '../../lib/api'
import type { ClientProbe, ClientTarget } from '../../lib/types'

export const CLIENT_TARGETS: ClientTarget[] = ['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains']

export const CLIENT_LABEL: Record<ClientTarget, string> = {
  workbuddy: 'WorkBuddy 桌面端',
  ide: 'CodeBuddy IDE',
  cli: 'CodeBuddy CLI',
  vscode: 'VS Code 插件',
  jetbrains: 'JetBrains 插件',
}

export const CLIENT_HINT: Record<ClientTarget, string> = {
  workbuddy: '桌面客户端，写入自身登录态文件',
  ide: '编辑器，按账号隔离会话目录',
  cli: '命令行入口，复用同一套凭据',
  vscode: 'VS Code 扩展（需本机已安装）',
  jetbrains: 'JetBrains 系列 IDE 扩展',
}

export type ClientRunningState = 'running' | 'stopped' | 'unknown'

export function runningState(probe: ClientProbe | undefined): ClientRunningState {
  if (!probe) return 'unknown'
  if (!probe.runningKnown) return 'unknown'
  return probe.running ? 'running' : 'stopped'
}

export const RUNNING_LABEL: Record<ClientRunningState, string> = {
  running: '运行中',
  stopped: '未运行',
  unknown: '运行状态未知',
}

export function runningTone(state: ClientRunningState): NonNullable<BadgeProps['tone']> {
  if (state === 'running') return 'success'
  if (state === 'stopped') return 'neutral'
  return 'warning'
}

export function findProbe(clients: ClientProbe[], target: ClientTarget): ClientProbe | undefined {
  return clients.find((client) => client.target === target)
}

/** 卡片上“当前账号”：优先用 accountIds（可多账号）映射昵称，旧字段兜底。 */
export function currentAccountLabel(
  probe: ClientProbe | undefined,
  accountNames: Map<string, string>,
): string {
  const ids = (probe?.accountIds ?? []).filter((id): id is string => Boolean(id))
  if (ids.length > 0) {
    return ids.map((id) => accountNames.get(id) ?? id).join('、')
  }
  const accountId = probe?.accountId
  if (!accountId) return '未记录'
  return accountNames.get(accountId) ?? accountId
}

/** sidecar 不可用（503 / sidecar_unavailable）：页面给出明确提示与重试。 */
export function isSidecarUnavailable(error: unknown): boolean {
  return error instanceof ApiError && (error.code === 'sidecar_unavailable' || error.status === 503)
}
