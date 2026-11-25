import { useMemo } from 'react'
import { cn } from '../../../lib/cn'

export interface TrendPoint {
  label: string
  requests: number
  tokens: number
}

export interface TrendChartProps {
  points: TrendPoint[]
  /** 画布高度（CSS 像素）。 */
  height?: number
  className?: string
}

const WIDTH = 640
const PAD_X = 18
const PAD_Y = 16

function buildPath(values: number[], max: number, height: number): string {
  if (values.length === 0) return ''
  const bottom = height - PAD_Y
  const usableX = WIDTH - PAD_X * 2
  const usableY = height - PAD_Y * 2
  return values
    .map((value, index) => {
      const x = PAD_X + (values.length === 1 ? usableX / 2 : (index * usableX) / (values.length - 1))
      const y = bottom - (max > 0 ? (value / max) * usableY : 0)
      return `${index === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}

/** 纯 SVG 趋势图：不引入图表库，随页面按需加载。 */
export default function TrendChart({ points, height = 180, className }: TrendChartProps) {
  const { areaPath, linePath, tokenPath, labels } = useMemo(() => {
    const requests = points.map((point) => point.requests)
    const tokens = points.map((point) => point.tokens)
    const maxRequests = Math.max(...requests, 1)
    const maxTokens = Math.max(...tokens, 1)
    const line = buildPath(requests, maxRequests, height)
    const bottom = height - PAD_Y
    const firstX = PAD_X
    const lastX =
      points.length <= 1
        ? PAD_X + (WIDTH - PAD_X * 2) / 2
        : PAD_X + (WIDTH - PAD_X * 2)
    const area = line ? `${line} L${lastX.toFixed(1)},${bottom} L${firstX.toFixed(1)},${bottom} Z` : ''
    const grid = points.filter((_, index) => {
      if (points.length <= 3) return true
      return index === 0 || index === points.length - 1 || index === Math.floor(points.length / 2)
    })
    return { areaPath: area, linePath: line, tokenPath: buildPath(tokens, maxTokens, height), labels: grid }
  }, [points, height])

  const gridLines = [0.25, 0.5, 0.75, 1]

  return (
    <div className={cn('w-full', className)} data-testid="trend-chart">
      <div style={{ height }} className="w-full">
        <svg
          viewBox={`0 0 ${WIDTH} ${height}`}
          preserveAspectRatio="none"
          role="img"
          aria-label="请求与 token 趋势"
          className="h-full w-full"
        >
        {gridLines.map((ratio) => (
          <line
            key={ratio}
            x1={PAD_X}
            x2={WIDTH - PAD_X}
            y1={height - PAD_Y - (height - PAD_Y * 2) * ratio}
            y2={height - PAD_Y - (height - PAD_Y * 2) * ratio}
            className="stroke-slate-200 dark:stroke-slate-800"
            strokeDasharray="3 4"
          />
        ))}
        {areaPath ? (
          <path d={areaPath} className="fill-indigo-500/15 dark:fill-indigo-400/15" />
        ) : null}
        {linePath ? (
          <path
            d={linePath}
            fill="none"
            strokeWidth={2}
            vectorEffect="non-scaling-stroke"
            className="stroke-indigo-500 dark:stroke-indigo-400"
          />
        ) : null}
        {tokenPath ? (
          <path
            d={tokenPath}
            fill="none"
            strokeWidth={1.5}
            strokeDasharray="5 4"
            vectorEffect="non-scaling-stroke"
            className="stroke-emerald-500/80 dark:stroke-emerald-400/80"
          />
        ) : null}
        </svg>
      </div>

      <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-slate-400 dark:text-slate-500">
        <span>{labels[0]?.label ?? ''}</span>
        {labels.length > 2 ? <span>{labels[Math.floor(labels.length / 2)]?.label ?? ''}</span> : null}
        <span>{labels[labels.length - 1]?.label ?? ''}</span>
      </div>
      <div className="mt-1 flex items-center gap-3 text-[11px] text-slate-500 dark:text-slate-400">
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-sm bg-indigo-500/70 dark:bg-indigo-400/70" />
          请求数
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="h-0.5 w-3 bg-emerald-500/80 dark:bg-emerald-400/80" />
          Tokens
        </span>
      </div>
    </div>
  )
}
