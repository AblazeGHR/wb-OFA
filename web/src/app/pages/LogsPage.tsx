import { PlaceholderPage } from './PlaceholderPage'

export default function LogsPage() {
  return (
    <PlaceholderPage
      title="日志"
      milestone="M3"
      summary="按密钥、模型、状态码检索请求日志，定位上游超时与协议错误。"
      points={[
        'GET /api/logs?limit=&cursor=&keyId=&model=&status=',
        '记录首字耗时、总耗时、prompt/completion tokens 与积分消耗',
        '请求日志保留 90 天，按时间倒序索引',
      ]}
    />
  )
}
