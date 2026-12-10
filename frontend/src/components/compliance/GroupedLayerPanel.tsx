import React from 'react';
import { motion } from 'motion/react';
import { Layers, Crosshair, Trash2 } from 'lucide-react';
import { cn } from '../../lib/utils';
import { glassLightStyle } from '../../lib/glass';
import type { UserVectorLayerState } from '../../gis/contracts';
import {
  classifyComplianceLayerRole,
  COMPLIANCE_LAYER_STYLES,
  COMPLIANCE_ROLE_META,
} from '../../gis/complianceLayerPresets';

export interface GroupedLayerPanelProps {
  baseLayers: {
    admin: boolean;
    wms: boolean;
  };
  userLayers: UserVectorLayerState[];
  onToggleBaseLayer: (layer: 'admin' | 'wms') => void;
  onToggleUserLayer: (layerRef: string, visible: boolean) => void | Promise<void>;
  onFitUserLayer?: (layerRef: string) => void | Promise<void>;
  onClearUserLayers?: () => void;
  className?: string;
}

const LayerToggleSwitch: React.FC<{
  checked: boolean;
  label: string;
  onClick: () => void;
}> = ({ checked, label, onClick }) => (
  <button
    type="button"
    role="switch"
    aria-checked={checked}
    aria-label={label}
    onClick={onClick}
    className={`toggle-track shrink-0 ${checked ? 'on' : 'off'}`}
  >
    <motion.div
      className={`toggle-thumb ${checked ? 'on' : 'off'}`}
      animate={{ x: checked ? 16 : 2 }}
      transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
    />
  </button>
);

export const GroupedLayerPanel: React.FC<GroupedLayerPanelProps> = ({
  baseLayers,
  userLayers,
  onToggleBaseLayer,
  onToggleUserLayer,
  onFitUserLayer,
  onClearUserLayers,
  className,
}) => {
  const baselineVectorLayers: UserVectorLayerState[] = [];
  const siteLayers: UserVectorLayerState[] = [];
  const resultLayers: UserVectorLayerState[] = [];

  for (const layer of userLayers) {
    const role = classifyComplianceLayerRole(layer.name);
    const group = COMPLIANCE_ROLE_META[role].group;
    if (group === 'site') {
      siteLayers.push(layer);
    } else if (group === 'result') {
      resultLayers.push(layer);
    } else {
      baselineVectorLayers.push(layer);
    }
  }

  const renderUserLayerRow = (layer: UserVectorLayerState) => {
    const role = classifyComplianceLayerRole(layer.name);
    const accentHex = layer.style?.stroke?.color || COMPLIANCE_LAYER_STYLES[role].stroke.color;
    return (
      <div
        key={layer.layer_ref}
        className="flex items-center justify-between gap-2.5 py-0.5"
      >
        <div className="flex items-center gap-2 min-w-0">
          <span
            className="w-2 h-2 rounded-full shrink-0"
            style={{ backgroundColor: accentHex }}
          />
          <span
            className={cn(
              'text-xs font-medium truncate transition-colors',
              layer.visible ? 'text-on-background/85' : 'text-on-background/40'
            )}
            title={layer.name}
          >
            {layer.name}
          </span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {onFitUserLayer && (
            <button
              type="button"
              aria-label={`缩放定位 ${layer.name}`}
              title="缩放定位"
              onClick={() => void onFitUserLayer(layer.layer_ref)}
              className="w-6 h-6 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-primary-container/15 text-on-background/55 hover:text-primary-container transition-colors cursor-pointer"
            >
              <Crosshair className="w-3.5 h-3.5" strokeWidth={1.5} />
            </button>
          )}
          <LayerToggleSwitch
            checked={layer.visible}
            label={`切换图层 ${layer.name}`}
            onClick={() => void onToggleUserLayer(layer.layer_ref, !layer.visible)}
          />
        </div>
      </div>
    );
  };

  return (
    <div
      aria-label="业务分组图层控制"
      className={cn(
        'glass-light p-4 rounded-xl flex flex-col gap-3 max-h-[340px] overflow-y-auto no-scrollbar border border-outline w-64',
        className
      )}
      style={glassLightStyle}
    >
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Layers className="w-3.5 h-3.5 text-on-background/55" strokeWidth={1.5} />
          <span className="text-xs font-medium text-on-background/70">
            合规图层控制
          </span>
        </div>
        <div className="flex items-center gap-2">
          {userLayers.length > 0 && onClearUserLayers && (
            <button
              type="button"
              onClick={onClearUserLayers}
              aria-label="清空审查图层"
              title="清空全部待审与审查结果图层"
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] font-medium text-on-background/55 hover:text-red-500 hover:bg-red-500/10 transition-colors cursor-pointer"
            >
              <Trash2 className="w-3 h-3" strokeWidth={1.5} />
              <span>清空</span>
            </button>
          )}
          <span className="text-xs font-mono tabular-nums text-on-background/45">
            {2 + userLayers.length} 层
          </span>
        </div>
      </div>

      {/* Group 1: 管控底图要素层 */}
      <div className="space-y-2" data-layer-group="baseline">
        <div className="flex items-center gap-1.5 text-xs font-medium text-on-background/55">
          <span className="font-mono tabular-nums text-on-background/40">01</span>
          <span>管控底图要素层</span>
        </div>
        <div className="space-y-2 pl-1">
          {[
            { id: 'admin' as const, label: '行政区划', accent: '#f07040' },
            { id: 'wms' as const, label: '卫星底图', accent: '#06b6d4' },
          ].map((item) => {
            const isOn = baseLayers[item.id];
            return (
              <div key={item.id} className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: item.accent }}
                  />
                  <span
                    className={cn(
                      'text-xs font-medium transition-colors',
                      isOn ? 'text-on-background/85' : 'text-on-background/40'
                    )}
                  >
                    {item.label}
                  </span>
                </div>
                <LayerToggleSwitch
                  checked={isOn}
                  label={`切换图层 ${item.label}`}
                  onClick={() => onToggleBaseLayer(item.id)}
                />
              </div>
            );
          })}
          {baselineVectorLayers.map(renderUserLayerRow)}
        </div>
      </div>

      <div className="h-px bg-outline" />

      {/* Group 2: 待审拟建地块层 */}
      <div className="space-y-2" data-layer-group="site">
        <div className="flex items-center gap-1.5 text-xs font-medium text-on-background/55">
          <span className="font-mono tabular-nums text-on-background/40">02</span>
          <span>待审拟建地块层</span>
        </div>
        <div className="space-y-2 pl-1">
          {siteLayers.length > 0 ? (
            siteLayers.map(renderUserLayerRow)
          ) : (
            <p className="text-xs text-on-background/40">暂未导入待审地块</p>
          )}
        </div>
      </div>

      <div className="h-px bg-outline" />

      {/* Group 3: 合规审查结果层 */}
      <div className="space-y-2" data-layer-group="result">
        <div className="flex items-center gap-1.5 text-xs font-medium text-on-background/55">
          <span className="font-mono tabular-nums text-on-background/40">03</span>
          <span>合规审查结果层</span>
        </div>
        <div className="space-y-2 pl-1">
          {resultLayers.length > 0 ? (
            resultLayers.map(renderUserLayerRow)
          ) : (
            <p className="text-xs text-on-background/40">待生成管控带 / 压占 / 净用地</p>
          )}
        </div>
      </div>
    </div>
  );
};
