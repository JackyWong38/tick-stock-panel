import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { EChartsOption } from 'echarts'
import { useChartTheme } from '@/lib/theme'
import type { Bagholder50History } from '@/lib/api'

interface Props {
  points: Bagholder50History['points']
}

export function Bagholder50HistoryChart({ points }: Props) {
  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  const theme = useChartTheme()

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const chart = echarts.init(host, undefined, { renderer: 'canvas' })
    chartRef.current = chart
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => chart.resize()) : null
    observer?.observe(host)
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', onResize)
      chart.dispose()
      if (chartRef.current === chart) chartRef.current = null
    }
  }, [])

  useEffect(() => {
    const option: EChartsOption = {
      animation: false,
      grid: { top: 22, left: 12, right: 18, bottom: 28, containLabel: true },
      tooltip: {
        trigger: 'axis',
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.tooltipText, fontSize: 11 },
        formatter: params => {
          const row = Array.isArray(params) ? params[0] : params
          const value = Array.isArray(row?.value) ? row.value[1] : row?.value
          return `${row?.name ?? ''}<br/><span>理论指数点位</span>　<strong>${Number(value).toFixed(4)}</strong>`
        },
      },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: points.map(point => point.date),
        axisLine: { lineStyle: { color: theme.border } },
        axisTick: { show: false },
        axisLabel: { color: theme.text, fontSize: 10, hideOverlap: true, formatter: (value: string) => value.slice(0, 7) },
      },
      yAxis: {
        type: 'value',
        scale: true,
        splitNumber: 4,
        axisLabel: { color: theme.text, fontSize: 10, formatter: (value: number) => Number(value).toFixed(2) },
        splitLine: { lineStyle: { color: theme.grid, type: 'dashed' } },
      },
      series: [{
        name: '理论指数点位',
        type: 'line',
        data: points.map(point => point.close),
        showSymbol: false,
        smooth: false,
        lineStyle: { color: '#fb7185', width: 2 },
        areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(251,113,133,0.20)' },
          { offset: 1, color: 'rgba(251,113,133,0.01)' },
        ]) },
        emphasis: { focus: 'series' },
      }],
    }
    chartRef.current?.setOption(option, { notMerge: true })
  }, [points, theme])

  return <div ref={hostRef} role="img" aria-label="韭菜50理论指数历史曲线" className="h-[250px] w-full sm:h-[300px]" />
}
