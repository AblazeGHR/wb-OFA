import { lazy } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './app/layout/AppShell'

// 路由级代码分割：首屏只下载壳 + 账号页，占位页各成 chunk
const AccountsPage = lazy(() => import('./app/pages/AccountsPage'))
const GatewayPage = lazy(() => import('./app/pages/GatewayPage'))
const LogsPage = lazy(() => import('./app/pages/LogsPage'))
const StatsPage = lazy(() => import('./app/pages/StatsPage'))
const SettingsPage = lazy(() => import('./app/pages/SettingsPage'))

export default function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Navigate to="/accounts" replace />} />
        <Route path="accounts" element={<AccountsPage />} />
        <Route path="gateway" element={<GatewayPage />} />
        <Route path="logs" element={<LogsPage />} />
        <Route path="stats" element={<StatsPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/accounts" replace />} />
      </Route>
    </Routes>
  )
}
