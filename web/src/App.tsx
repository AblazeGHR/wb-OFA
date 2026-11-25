import { lazy } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './app/layout/AppShell'

// 路由级代码分割：首屏只下载壳 + 账号页，其余页面各自成 chunk
const AccountsPage = lazy(() => import('./app/pages/AccountsPage'))
const TasksPage = lazy(() => import('./app/pages/TasksPage'))
const ClientsPage = lazy(() => import('./app/pages/ClientsPage'))
const ModelsPage = lazy(() => import('./app/pages/ModelsPage'))
const PlaygroundPage = lazy(() => import('./app/pages/PlaygroundPage'))
const TokenStatsPage = lazy(() => import('./app/pages/TokenStatsPage'))
const SessionLinksPage = lazy(() => import('./app/pages/SessionLinksPage'))
const SessionsPage = lazy(() => import('./app/pages/SessionsPage'))
const SettingsPage = lazy(() => import('./app/pages/SettingsPage'))
const KeysPage = lazy(() => import('./app/pages/KeysPage'))
const LogsPage = lazy(() => import('./app/pages/LogsPage'))
const StatsPage = lazy(() => import('./app/pages/StatsPage'))

export default function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Navigate to="/accounts" replace />} />
        <Route path="accounts" element={<AccountsPage />} />
        <Route path="tasks" element={<TasksPage />} />
        <Route path="clients" element={<ClientsPage />} />
        <Route path="models" element={<ModelsPage />} />
        <Route path="playground" element={<PlaygroundPage />} />
        <Route path="token-stats" element={<TokenStatsPage />} />
        <Route path="session-links" element={<SessionLinksPage />} />
        <Route path="sessions" element={<SessionsPage />} />
        <Route path="gateway" element={<KeysPage />} />
        <Route path="logs" element={<LogsPage />} />
        <Route path="stats" element={<StatsPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/accounts" replace />} />
      </Route>
    </Routes>
  )
}
