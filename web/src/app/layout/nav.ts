import type { ComponentType, SVGProps } from 'react'
import {
  IconAccounts,
  IconChat,
  IconCpu,
  IconKey,
  IconLink,
  IconLogs,
  IconPlay,
  IconMonitor,
  IconSettings,
  IconStats,
  IconTasks,
  IconToken,
} from '../ui/icons'

export interface NavItem {
  to: string
  label: string
  /** 尚未开工的里程碑标记，只在导航上占位。 */
  milestone?: 'M3'
  icon: ComponentType<SVGProps<SVGSVGElement> & { className?: string }>
  /** 占位页文案 */
  summary: string
}

export const NAV_ITEMS: NavItem[] = [
  {
    to: '/accounts',
    label: '账号',
    icon: IconAccounts,
    summary: '账号库、扫码登录、积分查询、签到（M1/M2）',
  },
  {
    to: '/tasks',
    label: '任务',
    icon: IconTasks,
    summary: '签到/活跃/保活任务记录',
  },
  {
    to: '/clients',
    label: '本机',
    icon: IconMonitor,
    summary: '五端客户端探测与切号',
  },
  {
    to: '/sessions',
    label: '会话',
    icon: IconChat,
    summary: '会话浏览与跨账号复制',
  },
  {
    to: '/session-links',
    label: '关联会话',
    icon: IconLink,
    summary: '复制会话的关联组与同步',
  },
  {
    to: '/token-stats',
    label: 'Token 统计',
    icon: IconToken,
    summary: '本机会话 token 用量（只读扫描）',
  },
  {
    to: '/models',
    label: '模型',
    icon: IconCpu,
    summary: '模型目录、能力与实测积分',
  },
  {
    to: '/playground',
    label: '测试台',
    icon: IconPlay,
    summary: '管理员本地调试，流式透传',
  },
  {
    to: '/gateway',
    label: '密钥',
    icon: IconKey,
    summary: '网关 API 密钥、配额与白名单',
  },
  {
    to: '/logs',
    label: '日志',
    icon: IconLogs,
    summary: '请求日志检索与错误追踪',
  },
  {
    to: '/stats',
    label: '统计',
    icon: IconStats,
    summary: '用量、Token 与积分统计看板',
  },
  {
    to: '/settings',
    label: '设置',
    icon: IconSettings,
    summary: '调度、积分缓存与外观',
  },
]
