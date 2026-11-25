import { PlaceholderPage } from './PlaceholderPage'

export default function StatsPage() {
  return (
    <PlaceholderPage
      title="统计"
      milestone="M3"
      summary="用量、Token 与积分的概览、日/时聚合与模型维度排行。"
      points={[
        'GET /api/stats/overview|daily|hourly|models|keys',
        '按日与小时聚合 usage_daily / usage_hourly',
        '模型目录与积分倍率（GET /api/models）',
      ]}
    />
  )
}
