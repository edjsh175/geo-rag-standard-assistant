import React from 'react';
import { Wrench, Globe, CheckCircle2, XCircle, Clock } from 'lucide-react';
import { DisclosureRow } from './DisclosureRow';
import { GenericToolView } from './GenericToolView';
import { AgentToolItem } from './types';

export interface ToolRowProps { tool: AgentToolItem; paused?: boolean }

const titles: Record<string, string> = {
  retrieve_kb: '检索知识库', list_applicable_standards: '列出适用标准', search_evidence_memory: '检索历史证据', reuse_evidence: '激活历史证据',
  locate_map: '地图视角定位', select_region: '选择行政区', import_vector_dataset: '导入矢量数据集', set_layer_visibility: '图层显隐控制',
  set_vector_style: '更新矢量样式', fit_vector_layer: '缩放至图层范围', inspect_layer_features: '要素属性探查',
  get_feature_geometry: '提取要素空间几何', query_spatial_relation: 'PostGIS 空间关系查询', spatial_overlay: 'PostGIS 空间拓扑叠加', create_buffer: 'PostGIS 缓冲区分析', render_geojson_layer: '渲染 GeoJSON 图层', query_geospatial_data: 'GeoSQL 空间查询',
};

export const ToolRow: React.FC<ToolRowProps> = ({ tool, paused = false }) => {
  const icon = tool.status === 'running'
    ? <Clock className={`h-3.5 w-3.5 text-amber-500 ${paused ? '' : 'motion-reduce:animate-none animate-spin'}`} />
    : tool.status === 'waiting_browser'
      ? <Globe className={`h-3.5 w-3.5 text-sky-500 ${paused ? '' : 'motion-reduce:animate-none animate-pulse'}`} />
      : tool.status === 'succeeded'
        ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
        : <XCircle className="h-3.5 w-3.5 text-rose-500" />;
  const rowStatus = tool.status === 'succeeded' ? 'succeeded'
    : tool.status === 'failed' || tool.status === 'cancelled' ? 'failed'
      : tool.status === 'waiting_browser' ? 'waiting' : 'running';
  const title = titles[tool.toolName] || tool.toolName || '未知工具';
  return <DisclosureRow
    icon={tool.executionSite === 'browser' ? <Globe className="h-3.5 w-3.5 text-on-background/55" strokeWidth={1.5} /> : <Wrench className="h-3.5 w-3.5 text-on-background/55" strokeWidth={1.5} />}
    title={title}
    summary={`调用 ${tool.callId}${tool.executionSite === 'browser' ? ' · 浏览器地图运行时' : ''}`}
    status={rowStatus}
    badge={<div className="flex items-center gap-1.5 text-[11px] text-on-background/60">{icon}<span className="font-mono text-on-background/70">{tool.status}</span></div>}
    defaultExpanded={false}
  >
    <GenericToolView tool={tool} />
  </DisclosureRow>;
};
