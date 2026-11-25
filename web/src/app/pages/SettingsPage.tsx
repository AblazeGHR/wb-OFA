import { PlaceholderPage } from './PlaceholderPage'

export default function SettingsPage() {
  return (
    <PlaceholderPage
      title="设置"
      milestone="M3"
      summary="服务配置、上游代理、审计日志与管理端 token 的读取与修改。"
      points={[
        'GET/PUT /api/settings',
        '端口与数据目录的唯一来源是 data/config.json',
        '审计日志：登录、切号、删除账号、密钥变更',
        'OFA_ADMIN_TOKEN 管理端鉴权的开关与提示',
      ]}
    />
  )
}
