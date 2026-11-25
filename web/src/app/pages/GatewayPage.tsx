import { PlaceholderPage } from './PlaceholderPage'

export default function GatewayPage() {
  return (
    <PlaceholderPage
      title="网关"
      milestone="M3"
      summary="把账号池包装成 OpenAI Chat / OpenAI Responses / Anthropic Messages 兼容接口，并管理密钥、配额与白名单。"
      points={[
        'POST /v1/chat/completions、POST /v1/responses、POST /v1/messages、POST /v1/messages/count_tokens',
        '流式响应真正透传，不做“先缓冲再回放”',
        'GET/POST/DELETE /api/keys 与密钥轮换，明文只在创建时返回一次',
        '账号池选择、IP/模型白名单、配额与限流',
      ]}
    />
  )
}
