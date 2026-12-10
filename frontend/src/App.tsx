import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import {
  Layers,
  ArrowLeft,
  X,
  Download,
  FileText,
  RotateCcw,
  Bell,
  Radio,
  Settings,
  Sun,
  Moon,
  LogOut,
  Maximize2,
  Minimize2,
  BookOpen,
  ShieldCheck,
  PanelRightOpen
} from 'lucide-react';
import { motion, AnimatePresence, useReducedMotion } from 'motion/react';
import CesiumGlobe from './components/CesiumGlobe';
import OpenLayersMap from './components/OpenLayersMap';
import BootScreen from './components/BootScreen';
import Chat from './components/Chat';
import { KnowledgeBaseDrawer } from './components/KnowledgeBaseDrawer';
import { ComplianceResultPanel } from './components/compliance/ComplianceResultPanel';
import { GroupedLayerPanel } from './components/compliance/GroupedLayerPanel';
import {
  hasComplianceAnalysisSignal,
  projectComplianceReview,
} from './components/compliance/projectComplianceReview';
import type { WorkspaceMode } from './components/compliance/types';
import { useAuth } from './auth/AuthProvider';
import { ensureBackendHealth, loadProvinceCollection, resetBootstrapCache } from './lib/bootstrap';
import { cn } from './lib/utils';
import { drawerGlassStyle, glassLightStyle, glassStyle } from './lib/glass';
import { COMPLIANCE_PANEL_GAP, COMPLIANCE_PANEL_WIDTH } from './lib/mapViewport';
import { clearBrowserUserLayers, executeBrowserTool, getBrowserMapContext } from './gis/browserBridge';
import type { AvailableVectorFile, UserVectorLayerState } from './gis/contracts';
import { hideVectorDataset, listVectorDatasets } from './gis/fileReferenceStore';
import { useMapViewerState } from './hooks/useMapViewerState';
import { useAgentSession, resolveFollowUpContext } from './hooks/useAgentSession';
import { useDocumentManager, isIndexedStatus, indexingStatusLabel } from './hooks/useDocumentManager';

export { resolveFollowUpContext };

type BootCeremonyStage = 'loading' | 'ready' | 'entering' | 'done';

const getBootErrorMessage = (error: unknown): string => {
  if (error instanceof Error) {
    return error.message;
  }
  return '系统初始化失败，请稍后重试。';
};

export default function App() {
  const { logout, user, updateQuota } = useAuth();
  const isVisitor = user?.role === 'visitor';
  const reduceMotion = useReducedMotion();

  // ==================== 1. 主题管理 ====================
  const [theme, setTheme] = useState<'dark' | 'light'>('dark');

  // ==================== 2. 三大核心业务 Hooks ====================
  const map = useMapViewerState();
  const doc = useDocumentManager();
  const { selectedDocument, isDrawerOpen, setIsDrawerOpen } = doc;

  // Authority invariant: Browser/UI-observed map state is authoritative.
  // Natural-language text must not mutate map facts before Controller interpretation.
  const activeRegion = map.activeRegion;
  const regionContext = activeRegion;

  const handleDocumentsFound = useCallback((documents: any[]) => {
    doc.setSearchResults((prev) => {
      const seen = new Set(prev.map((item) => item.id));
      const next = [...prev];
      for (const d of documents) {
        if (!d?.id || seen.has(d.id)) continue;
        seen.add(d.id);
        next.push({
          id: d.id,
          score: 0.8,
          document: d,
          highlights: {},
          explanation: '来自聊天上下文',
        });
      }
      return next;
    });
  }, [doc]);

  // ==================== 2.5 双模式合规工作台状态 ====================
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>('knowledge');
  const [kbDrawerOpen, setKbDrawerOpen] = useState(false);
  const [clearedLayersTurnId, setClearedLayersTurnId] = useState<string | null>(null);

  const session = useAgentSession({
    user,
    updateQuota,
    activeRegion: map.activeRegion,
    setActiveRegion: map.setActiveRegion,
    selectedDocument: doc.selectedDocument,
    onDocumentsFound: handleDocumentsFound,
    complianceMode: workspaceMode === 'compliance',
  });

  const [compliancePanelOpen, setCompliancePanelOpen] = useState(true);
  const [userLayers, setUserLayers] = useState<UserVectorLayerState[]>([]);
  const [availableFiles, setAvailableFiles] = useState<AvailableVectorFile[]>(() => listVectorDatasets());

  const syncUserLayers = useCallback(() => {
    const context = getBrowserMapContext();
    setUserLayers(context?.user_layers ? [...context.user_layers] : []);
    setAvailableFiles(context?.available_files ? [...context.available_files] : listVectorDatasets());
  }, []);

  const handleVectorFilesSelected = useCallback(
    async (files: File[]) => {
      const datasetName = await session.handleVectorFilesSelected(files);
      setAvailableFiles(getBrowserMapContext()?.available_files ?? listVectorDatasets());
      return datasetName;
    },
    [session]
  );

  useEffect(() => {
    syncUserLayers();
  }, [
    syncUserLayers,
    session.activeTurn,
    session.messages,
    session.isChatLoading,
    workspaceMode,
    map.viewMode,
  ]);

  const latestAssistantWithContext = useMemo(() => {
    for (let i = session.messages.length - 1; i >= 0; i -= 1) {
      const msg = session.messages[i];
      if (
        msg.role === 'assistant' &&
        (msg.metadata?.agent_turn || (msg.metadata?.citations?.length ?? 0) > 0)
      ) {
        return msg;
      }
    }
    return null;
  }, [session.messages]);

  const latestComplianceTurn =
    session.activeTurn ?? latestAssistantWithContext?.metadata?.agent_turn ?? null;
  const latestCitations = session.activeTurn
    ? []
    : (latestAssistantWithContext?.metadata?.citations ?? []);

  const currentTurnId = latestComplianceTurn?.turnId ?? null;
  const layersCleared = Boolean(
    clearedLayersTurnId && (clearedLayersTurnId === currentTurnId || clearedLayersTurnId === '__cleared__')
  );

  const complianceModel = useMemo(
    () =>
      projectComplianceReview({
        turn: latestComplianceTurn,
        citations: latestCitations,
        userLayers,
        activeRegionName: map.activeRegion?.name,
        layersCleared,
      }),
    [latestComplianceTurn, latestCitations, userLayers, map.activeRegion?.name, layersCleared]
  );

  const hasComplianceSignal = useMemo(
    () => hasComplianceAnalysisSignal(latestComplianceTurn, userLayers),
    [latestComplianceTurn, userLayers]
  );

  const showComplianceWorkbench = workspaceMode === 'compliance' && map.viewMode === '2D';
  const complianceExtraRightPadding =
    showComplianceWorkbench && compliancePanelOpen
      ? COMPLIANCE_PANEL_WIDTH + COMPLIANCE_PANEL_GAP
      : 0;

  const handleWorkspaceModeChange = useCallback(
    (nextMode: WorkspaceMode) => {
      setWorkspaceMode(nextMode);
      if (nextMode === 'compliance') {
        setCompliancePanelOpen(true);
        if (map.viewMode === '3D') {
          map.handleViewModeSwitch('2D');
        }
        syncUserLayers();
      }
    },
    [map, syncUserLayers]
  );

  const handleToggleUserLayer = useCallback(async (layerRef: string, visible: boolean) => {
    try {
      const receipt = await executeBrowserTool('ui-compliance', `ui-vis-${Date.now()}-${layerRef}`, {
        type: 'set_layer_visibility',
        target: '2d',
        payload: { layer_ref: layerRef, visible },
      });
      if (receipt.map_context?.user_layers) {
        setUserLayers([...receipt.map_context.user_layers]);
      }
    } catch (error) {
      console.warn('切换矢量图层可见性失败:', error);
    }
  }, []);

  const handleFitUserLayer = useCallback(async (layerRef: string) => {
    try {
      await executeBrowserTool('ui-compliance', `ui-fit-${Date.now()}-${layerRef}`, {
        type: 'fit_vector_layer',
        target: '2d',
        payload: { layer_ref: layerRef },
      });
    } catch (error) {
      console.warn('缩放定位矢量图层失败:', error);
    }
  }, []);

  const handleClearUserLayers = useCallback(() => {
    if (clearBrowserUserLayers()) {
      setUserLayers([]);
      setClearedLayersTurnId(currentTurnId ?? '__cleared__');
    }
  }, [currentTurnId]);

  const handleRemoveVectorFile = useCallback((fileRef: string) => {
    if (hideVectorDataset(fileRef)) {
      setAvailableFiles(listVectorDatasets());
    }
  }, []);

  const handleFillExamplePrompt = useCallback(
    (prompt: string) => {
      session.setChatInput(prompt);
    },
    [session]
  );

  // ==================== 3. 引导开屏状态 ====================
  const [bootStatus, setBootStatus] = useState('正在检查服务健康状态');
  const [bootDetail, setBootDetail] = useState('请稍候，系统正在恢复安全会话与地图核心资源。');
  const [bootError, setBootError] = useState<string | null>(null);
  const [bootBaseReady, setBootBaseReady] = useState(false);
  const [bootRetryKey, setBootRetryKey] = useState(0);
  const [bootStage, setBootStage] = useState<BootCeremonyStage>('loading');
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const enterCeremonyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
    const initialTheme = mediaQuery.matches ? 'dark' : 'light';
    setTheme(initialTheme);
    document.documentElement.dataset.theme = initialTheme;

    const handler = (e: MediaQueryListEvent) => {
      const newTheme = e.matches ? 'dark' : 'light';
      setTheme(newTheme);
      document.documentElement.dataset.theme = newTheme;
    };
    mediaQuery.addEventListener('change', handler);
    return () => mediaQuery.removeEventListener('change', handler);
  }, []);

  const handleThemeChange = (newTheme: 'dark' | 'light') => {
    setTheme(newTheme);
    document.documentElement.dataset.theme = newTheme;
    if (newTheme === 'light' && map.layers.wms) {
      map.setLayers((prev) => ({ ...prev, wms: false }));
    }
  };

  const retryBoot = useCallback(() => {
    if (enterCeremonyTimerRef.current) {
      window.clearTimeout(enterCeremonyTimerRef.current);
      enterCeremonyTimerRef.current = null;
    }
    resetBootstrapCache();
    setBootError(null);
    setBootBaseReady(false);
    setBootStage('loading');
    setBootRetryKey((prev) => prev + 1);
  }, []);

  const handleEnterSystem = useCallback(() => {
    if (bootStage !== 'ready') return;

    setBootStage('entering');
    setBootStatus('正在展开主控界面');
    setBootDetail('地图已就绪，正在唤醒控制台与检索工作台。');

    if (enterCeremonyTimerRef.current) {
      window.clearTimeout(enterCeremonyTimerRef.current);
    }

    enterCeremonyTimerRef.current = window.setTimeout(() => {
      setBootStage('done');
      enterCeremonyTimerRef.current = null;
    }, reduceMotion ? 260 : 1280);
  }, [bootStage, reduceMotion]);

  const handleLogout = useCallback(async () => {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await logout();
    } finally {
      setIsLoggingOut(false);
    }
  }, [isLoggingOut, logout]);

  useEffect(() => {
    let cancelled = false;

    const runBootSequence = async () => {
      try {
        setBootError(null);
        setBootBaseReady(false);
        setBootStatus('正在检查服务健康状态');
        setBootDetail('正在确认核心接口与数据服务可用性。');
        await ensureBackendHealth();
        if (cancelled) return;

        setBootStatus('正在预加载行政区划数据');
        setBootDetail('正在准备首屏地图所需的核心行政区划资源。');
        await loadProvinceCollection();
        if (cancelled) return;

        setBootBaseReady(true);
        setBootStatus('正在准备地图引擎');
        setBootDetail('地图引擎初始化完成后即可进入主界面。');
      } catch (error) {
        if (cancelled) return;
        setBootError(getBootErrorMessage(error));
      }
    };

    runBootSequence();

    return () => {
      cancelled = true;
    };
  }, [bootRetryKey]);

  useEffect(() => {
    if (bootError || !bootBaseReady || !map.mapReady[map.viewMode] || bootStage !== 'loading') return;

    setBootStage('ready');
    setBootStatus('系统准备就绪');
    setBootDetail('地图与核心资源已完成加载，点击一次进入系统。');
  }, [bootBaseReady, bootError, bootStage, map.mapReady, map.viewMode]);

  useEffect(() => {
    return () => {
      if (enterCeremonyTimerRef.current) {
        window.clearTimeout(enterCeremonyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!bootBaseReady || bootError || bootStage !== 'loading' || map.mapReady[map.viewMode]) return;
    setBootStatus(map.viewMode === '3D' ? '正在准备三维地图视图' : '正在准备二维地图视图');
    setBootDetail('正在完成首屏地图初始化，请稍候。');
  }, [bootBaseReady, bootError, bootStage, map.mapReady, map.viewMode]);

  const showBootOverlay = !!bootError || bootStage !== 'done';
  const uiVisible = bootStage === 'entering' || bootStage === 'done';
  const uiInteractive = bootStage === 'done';
  const bootPhase = bootError
    ? 'loading'
    : bootStage === 'ready'
      ? 'ready'
      : bootStage === 'entering'
        ? 'entering'
        : 'loading';

  const getLayerTransition = (delay: number) =>
    reduceMotion
      ? { duration: 0.16, delay: Math.min(delay, 0.06), ease: [0.22, 1, 0.36, 1] as const }
      : { duration: 0.32, delay, ease: [0.22, 1, 0.36, 1] as const };

  const chatPanelTransition = reduceMotion
    ? { duration: 0.16, delay: bootStage === 'done' ? 0 : 0.06, ease: [0.22, 1, 0.36, 1] as const }
    : {
        duration: 0.36,
        delay: bootStage === 'done' ? 0 : 0.24,
        ease: [0.22, 1, 0.36, 1] as const,
      };

  return (
    <div className="relative w-full h-screen text-on-background font-sans overflow-hidden" style={{ background: 'var(--color-background)' }}>
      {/* Background Map Layer */}
      <motion.section
        className="absolute inset-0 z-0 overflow-hidden"
        initial={false}
        animate={{
          opacity: bootStage === 'loading' ? 0.7 : bootStage === 'ready' ? 0.86 : 1,
          scale: uiVisible ? 1 : reduceMotion ? 1.01 : 1.03,
          filter: uiVisible
            ? 'blur(0px) saturate(1) brightness(1)'
            : reduceMotion
              ? 'blur(2px) saturate(0.92) brightness(0.88)'
              : 'blur(12px) saturate(0.82) brightness(0.72)',
        }}
        transition={
          reduceMotion
            ? { duration: 0.22, ease: [0.22, 1, 0.36, 1] }
            : { duration: 0.48, ease: [0.22, 1, 0.36, 1] }
        }
        style={{ background: '#08080b', pointerEvents: uiInteractive ? 'auto' : 'none' }}
      >
        <CesiumGlobe
          theme={theme}
          visible={map.viewMode === '3D'}
          layoutMode={map.mapLayoutMode}
          viewportWidth={map.viewportWidth}
          layers={map.layers}
          onReady={map.handleMapReady3D}
          onAgentLayerVisibilityChange={map.handleAgentLayerVisibilityChange}
        />
        <OpenLayersMap
          theme={theme}
          visible={map.viewMode === '2D'}
          layoutMode={map.mapLayoutMode}
          viewportWidth={map.viewportWidth}
          extraRightPadding={complianceExtraRightPadding}
          layers={map.layers}
          userLayers={userLayers}
          hideInspector={kbDrawerOpen}
          onReady={map.handleMapReady2D}
          onAgentLayerVisibilityChange={map.handleAgentLayerVisibilityChange}
        />
      </motion.section>

      {showBootOverlay ? (
        <BootScreen
          compact
          phase={bootPhase}
          status={bootStatus}
          detail={bootDetail}
          error={bootError}
          onAction={bootError ? retryBoot : undefined}
          onPrimaryAction={bootError ? undefined : handleEnterSystem}
          primaryActionLabel="进入系统"
        />
      ) : null}

      {/* Floating Header */}
      <motion.header
        className={cn(
          'fixed top-4 left-4 right-4 z-50 glass h-12 rounded-2xl flex items-center justify-between px-5 border border-outline',
          uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
        )}
        initial={false}
        animate={{
          opacity: uiVisible ? 1 : 0,
          y: uiVisible ? 0 : reduceMotion ? -4 : -8,
        }}
        transition={getLayerTransition(reduceMotion ? 0.02 : 0.12)}
        style={{
          ...glassStyle,
          boxShadow: theme === 'light' ? '0 4px 16px rgba(0,0,0,0.06)' : 'none',
        }}
      >
        <div className="flex items-center gap-5">
          <div className="flex items-center gap-2.5 font-headline">
            <div className="relative w-4 h-4 shrink-0">
              <div className="absolute inset-0 rotate-45 rounded-[3px] bg-primary-container" />
              <div className="absolute inset-[3px] rotate-45 rounded-[1px]" style={{ background: 'var(--color-background)' }} />
            </div>
            <span className="text-sm font-medium text-on-background">标准规范</span>
            <span className="text-sm text-on-background/25">·</span>
            <span className="text-sm text-on-background/60">智能空间查询系统</span>
          </div>
          <nav className="flex items-center h-12 ml-2 gap-1">
            <button
              type="button"
              onClick={() => setKbDrawerOpen(false)}
              className={cn(
                'text-xs font-medium h-full flex items-center px-3 transition-colors cursor-pointer',
                !kbDrawerOpen ? 'nav-active' : 'text-on-background/50 hover:text-on-background/85'
              )}
            >
              检索
            </button>
            <button
              type="button"
              onClick={() => setKbDrawerOpen((prev) => !prev)}
              aria-expanded={kbDrawerOpen}
              className={cn(
                'text-xs font-medium h-full flex items-center px-3 transition-colors cursor-pointer',
                kbDrawerOpen ? 'nav-active' : 'text-on-background/50 hover:text-on-background/85'
              )}
            >
              知识库
            </button>
            {!isVisitor && (
              <a
                className="text-xs font-medium h-full flex items-center px-3 text-on-background/35 opacity-60 cursor-not-allowed"
                href="#"
                aria-disabled="true"
                title="演示预留功能"
                onClick={(e) => e.preventDefault()}
              >
                系统管理
              </a>
            )}
          </nav>
          {/* Workspace Dual-Mode Segmented Control */}
          <div
            role="tablist"
            aria-label="工作台模式切换"
            className="flex bg-on-background/5 p-1 rounded-xl border border-outline gap-1"
          >
            <button
              type="button"
              role="tab"
              aria-selected={workspaceMode === 'knowledge'}
              onClick={() => handleWorkspaceModeChange('knowledge')}
              className={cn(
                'flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer',
                workspaceMode === 'knowledge'
                  ? theme === 'light'
                    ? 'bg-white text-on-background shadow-xs'
                    : 'bg-white/10 text-on-background'
                  : 'text-on-background/55 hover:text-on-background/85'
              )}
            >
              <BookOpen className="w-4 h-4" strokeWidth={1.5} />
              文档检索
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={workspaceMode === 'compliance'}
              onClick={() => handleWorkspaceModeChange('compliance')}
              className={cn(
                'relative flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer',
                workspaceMode === 'compliance'
                  ? theme === 'light'
                    ? 'bg-white text-on-background shadow-xs'
                    : 'bg-white/10 text-on-background'
                  : 'text-on-background/55 hover:text-on-background/85'
              )}
            >
              <ShieldCheck className="w-4 h-4" strokeWidth={1.5} />
              合规审查
              {workspaceMode === 'knowledge' && hasComplianceSignal && (
                <span
                  aria-label="已有合规审查结果"
                  className="w-1.5 h-1.5 rounded-full bg-primary-container"
                />
              )}
            </button>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-500/8 border border-emerald-500/20">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
            <span className="text-xs font-medium text-emerald-600 dark:text-emerald-400">已连接</span>
          </div>
          <div className="flex gap-1.5 items-center">
            <div className="flex bg-on-background/5 p-1 rounded-xl border border-outline gap-1 mr-1">
              <button
                type="button"
                onClick={() => handleThemeChange('light')}
                className={cn(
                  'flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer',
                  theme === 'light' ? 'bg-white text-on-background shadow-xs' : 'text-on-background/50 hover:text-on-background/80'
                )}
              >
                <Sun className="w-4 h-4" strokeWidth={1.5} /> 日间
              </button>
              <button
                type="button"
                onClick={() => handleThemeChange('dark')}
                className={cn(
                  'flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer',
                  theme === 'dark' ? 'bg-white/10 text-on-background' : 'text-on-background/50 hover:text-on-background/80'
                )}
              >
                <Moon className="w-4 h-4" strokeWidth={1.5} /> 夜间
              </button>
            </div>

            <button
              type="button"
              disabled
              aria-disabled="true"
              aria-label="实时信号（演示预留功能）"
              title="演示预留功能"
              className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 border border-outline text-on-background/35 opacity-50 cursor-not-allowed"
            >
              <Radio className="w-4 h-4" strokeWidth={1.5} />
            </button>
            <button
              type="button"
              disabled
              aria-disabled="true"
              aria-label="消息通知（演示预留功能）"
              title="演示预留功能"
              className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 border border-outline text-on-background/35 opacity-50 cursor-not-allowed"
            >
              <Bell className="w-4 h-4" strokeWidth={1.5} />
            </button>
            <button
              type="button"
              disabled
              aria-disabled="true"
              aria-label="工作台设置（演示预留功能）"
              title="演示预留功能"
              className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 border border-outline text-on-background/35 opacity-50 cursor-not-allowed"
            >
              <Settings className="w-4 h-4" strokeWidth={1.5} />
            </button>
          </div>
          <button
            type="button"
            onClick={handleLogout}
            disabled={isLoggingOut}
            className="inline-flex h-8 items-center gap-2 rounded-lg border border-outline bg-on-background/5 px-3 text-xs font-medium text-on-background/75 transition-colors hover:bg-on-background/10 hover:text-on-background disabled:opacity-60 cursor-pointer"
          >
            <span className="flex h-5 w-5 items-center justify-center rounded bg-primary-container/15 text-xs font-mono text-primary-container">
              {(user?.username?.slice(0, 1) || 'A').toUpperCase()}
            </span>
            <span className="hidden sm:inline">{isLoggingOut ? '退出中' : '退出登录'}</span>
            <LogOut className="h-4 w-4 text-on-background/55" strokeWidth={1.5} />
          </button>
        </div>
      </motion.header>

      {/* Floating Overlay Controls / Content */}
      <main className="absolute inset-0 pointer-events-none z-10">
        {/* Bottom-Left Control Stack: Reset View + Layer Controls / Grouped Layer Panel */}
        <motion.div
          className={cn(
            'absolute bottom-16 left-6 z-10 flex flex-col items-start gap-3',
            uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
          )}
          initial={false}
          animate={{
            opacity: uiVisible ? 1 : 0,
            y: uiVisible ? 0 : reduceMotion ? 4 : 10,
          }}
          transition={getLayerTransition(reduceMotion ? 0.03 : 0.16)}
        >
          <motion.button
            type="button"
            whileTap={{ scale: 0.98 }}
            onClick={map.resetView}
            className="glass-light flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium text-on-background/85 border border-outline hover:border-primary-container/35 hover:text-primary-container transition-colors cursor-pointer"
            style={{
              ...glassLightStyle,
              boxShadow: theme === 'light' ? '0 2px 8px rgba(0,0,0,0.06)' : 'none',
            }}
          >
            <RotateCcw className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
            复位视角
          </motion.button>

          {showComplianceWorkbench ? (
            <GroupedLayerPanel
              baseLayers={map.layers}
              userLayers={userLayers}
              onToggleBaseLayer={map.toggleLayer}
              onToggleUserLayer={handleToggleUserLayer}
              onFitUserLayer={handleFitUserLayer}
              onClearUserLayers={handleClearUserLayers}
            />
          ) : (
            <div
              className="glass-light p-4 rounded-xl flex flex-col gap-3 border border-outline min-w-[176px]"
              style={{
                ...glassLightStyle,
                boxShadow: theme === 'light' ? '0 4px 16px rgba(0,0,0,0.06)' : 'none',
              }}
            >
              <div className="flex items-center gap-2">
                <Layers className="w-4 h-4 text-on-background/55" strokeWidth={1.5} />
                <span className="text-xs font-medium text-on-background/60">图层控制</span>
              </div>
              {[
                { id: 'admin', label: '行政区划' },
                { id: 'wms', label: '卫星底图' }
              ].map((layer) => {
                const isOn = map.layers[layer.id as keyof typeof map.layers];
                return (
                  <div key={layer.id} className="flex items-center justify-between gap-4">
                    <span className={cn('text-sm font-medium transition-colors', isOn ? 'text-on-background/85' : 'text-on-background/45')}>{layer.label}</span>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={isOn}
                      aria-label={`切换图层 ${layer.label}`}
                      className={`toggle-track ${isOn ? 'on' : 'off'}`}
                      onClick={() => map.toggleLayer(layer.id as keyof typeof map.layers)}
                    >
                      <motion.span
                        className={`toggle-thumb ${isOn ? 'on' : 'off'}`}
                        animate={{ x: isOn ? 16 : 2 }}
                        transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
                      />
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </motion.div>

        {/* Info Badge - Top Left (below header) */}
        <motion.div
          className={cn(
            'absolute top-20 left-6 z-10',
            uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
          )}
          initial={false}
          animate={{
            opacity: uiVisible ? 1 : 0,
            y: uiVisible ? 0 : reduceMotion ? 4 : 8,
          }}
          transition={getLayerTransition(reduceMotion ? 0.04 : 0.14)}
        >
          <AnimatePresence mode="wait">
            <motion.div
              key={map.activeRegion?.adcode ?? 'overview'}
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
              className="glass-light flex flex-col items-start px-4 py-3 rounded-xl border border-outline"
              style={{
                ...glassLightStyle,
                boxShadow: theme === 'light' ? '0 4px 16px rgba(0,0,0,0.06)' : 'none',
              }}
            >
              {map.activeRegion ? (
                <>
                  <div className="flex items-center gap-2">
                    <span className="w-2 h-2 rounded-full bg-primary-container shrink-0" />
                    <span className="font-headline font-medium text-lg text-on-background">{map.activeRegion.name}</span>
                  </div>
                  <span className="font-mono text-xs tabular-nums mt-0.5 text-on-background/55">ADCODE · {map.activeRegion.adcode}</span>
                </>
              ) : (
                <>
                  <span className="font-headline font-medium text-lg text-on-background/85">中国全貌</span>
                  <span className="font-mono text-xs tabular-nums mt-0.5 text-on-background/45">全国总览</span>
                </>
              )}
            </motion.div>
          </AnimatePresence>
        </motion.div>

        {/* Mode Switcher - Bottom Center */}
        <motion.div
          className={cn(
            'absolute bottom-4 left-1/2 -translate-x-1/2 z-10',
            uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
          )}
          initial={false}
          animate={{
            opacity: uiVisible ? 1 : 0,
            y: uiVisible ? 0 : reduceMotion ? 4 : 10,
          }}
          transition={getLayerTransition(reduceMotion ? 0.05 : 0.22)}
        >
          <div
            className="glass p-1 rounded-xl flex gap-1 border border-outline"
            style={{
              ...glassStyle,
              boxShadow: theme === 'light' ? '0 4px 16px rgba(0,0,0,0.06)' : 'none',
            }}
          >
            {(['3D 地球', '2D 地图'] as const).map((label, i) => {
              const mode = i === 0 ? '3D' : '2D';
              const active = map.viewMode === mode;
              return (
                <button
                  type="button"
                  key={mode}
                  onClick={() => map.handleViewModeSwitch(mode)}
                  className={cn(
                    'px-4 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer',
                    active
                      ? 'bg-primary-container text-on-primary-fixed'
                      : 'text-on-background/55 hover:text-on-background/85'
                  )}
                >{label}</button>
              );
            })}
          </div>
        </motion.div>

        {/* Compliance Result Panel - Collapsible Beside Chat (2D Compliance Mode Only) */}
        <AnimatePresence>
          {showComplianceWorkbench && compliancePanelOpen && (
            <motion.div
              key="compliance-result-panel"
              className={cn(
                'absolute top-20 bottom-16 z-20',
                uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
              )}
              style={{
                right: `${map.chatPanelWidth + 24 + COMPLIANCE_PANEL_GAP}px`,
                width: `${COMPLIANCE_PANEL_WIDTH}px`,
              }}
              initial={{ opacity: 0, x: reduceMotion ? 4 : 12 }}
              animate={{ opacity: uiVisible ? 1 : 0, x: 0 }}
              exit={{ opacity: 0, x: reduceMotion ? 4 : 12 }}
              transition={getLayerTransition(0)}
            >
              <ComplianceResultPanel
                model={complianceModel}
                onClose={() => setCompliancePanelOpen(false)}
                onCitationClick={doc.handleCitationClick}
                onToggleLayerVisibility={handleToggleUserLayer}
                onFitLayer={handleFitUserLayer}
                onFillExamplePrompt={handleFillExamplePrompt}
              />
            </motion.div>
          )}
          {showComplianceWorkbench && !compliancePanelOpen && (
            <motion.div
              key="compliance-result-expand-pill"
              className={cn(
                'absolute top-20 z-20',
                uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
              )}
              style={{ right: `${map.chatPanelWidth + 24 + 12}px` }}
              initial={{ opacity: 0, x: 8 }}
              animate={{ opacity: uiVisible ? 1 : 0, x: 0 }}
              exit={{ opacity: 0, x: 8 }}
              transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
            >
              <button
                type="button"
                onClick={() => setCompliancePanelOpen(true)}
                className="glass-light flex items-center gap-2 px-3 py-2 rounded-xl text-xs font-medium text-on-background/85 hover:text-primary-container border border-outline transition-colors cursor-pointer"
                style={{
                  ...glassLightStyle,
                  boxShadow: theme === 'light' ? '0 4px 16px rgba(0,0,0,0.06)' : 'none',
                }}
              >
                <PanelRightOpen className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
                合规结果
              </button>
            </motion.div>
          )}
        </AnimatePresence>

        {/* AI Chat Panel - Floating Right */}
        <motion.div
          className={cn(
            'absolute top-20 bottom-6 right-6 z-20',
            uiInteractive ? 'pointer-events-auto' : 'pointer-events-none'
          )}
          initial={false}
          animate={{
            opacity: uiVisible ? 1 : 0,
            width: map.chatPanelWidth,
            y: uiVisible ? 0 : reduceMotion ? 4 : 10,
          }}
          transition={chatPanelTransition}
        >
          <div
            className="h-full rounded-2xl overflow-hidden glass border border-outline"
            style={{
              ...glassStyle,
              boxShadow: theme === 'light' ? '0 8px 24px rgba(0,0,0,0.06)' : 'none',
            }}
          >
            <Chat
              messages={session.messages}
              onSendMessage={session.handleChatSubmit}
              onVectorFilesSelected={handleVectorFilesSelected}
              onRemoveVectorFile={handleRemoveVectorFile}
              availableFiles={availableFiles}
              reviewerEnabled={session.reviewerEnabled}
              onReviewerEnabledChange={session.setReviewerEnabled}
              sessions={session.agentSessions}
              activeSessionId={session.activeSessionId}
              sessionLoading={session.isHistoryRestoring}
              onRefreshSessions={session.refreshAgentSessions}
              onCreateSession={session.handleCreateAgentSession}
              onSelectSession={session.selectAgentSession}
              onDeleteSession={session.handleDeleteAgentSession}
              panelWidth={map.chatPanelWidth}
              isLoading={session.isChatLoading}
              activeTurn={session.activeTurn}
              onStopGeneration={session.handleStopGeneration}
              inputValue={session.chatInput}
              onInputChange={session.setChatInput}
              onCitationClick={doc.handleCitationClick}
              disabled={doc.isSearching || session.isHistoryRestoring || session.historyRestoreError}
              headerAction={
                <div className="flex items-center gap-2">
                  {session.historyRestoreError && (
                    <button
                      type="button"
                      onClick={session.retryHistoryRestore}
                      className="text-xs px-2 py-1 rounded-lg bg-surface-variant/60 hover:bg-surface-variant border border-outline text-on-background transition-colors cursor-pointer"
                    >重试恢复</button>
                  )}
                  <motion.button
                    type="button"
                    aria-label={map.chatExpanded ? '收起对话框' : '展开对话框'}
                    title={map.chatExpanded ? '收起对话框' : '展开对话框'}
                    onClick={() => map.setChatExpanded((value) => !value)}
                    whileTap={{ scale: 0.97 }}
                    className="w-8 h-8 rounded-lg flex items-center justify-center transition-colors bg-surface-variant/50 hover:bg-surface-variant border border-outline text-on-background/70 hover:text-on-background cursor-pointer"
                  >
                    {map.chatExpanded ? (
                      <Minimize2 className="w-4 h-4" strokeWidth={1.5} />
                    ) : (
                      <Maximize2 className="w-4 h-4" strokeWidth={1.5} />
                    )}
                  </motion.button>
                </div>
              }
              title="Sentinel GeoAI"
              status={
                session.isHistoryRestoring
                  ? '正在恢复会话历史…'
                  : session.historyRestoreError
                    ? '会话恢复失败，请重试'
                    : user?.role === 'visitor'
                  ? user.quota?.exhausted
                    ? '访客模式 · AI 额度已用完'
                    : `访客模式 · AI 剩余 ${user.quota?.remaining ?? 0}/${user.quota?.daily_limit ?? 10}`
                  : '模型就绪 · RAG 已同步'
              }
              quickTags={['#城镇开发边界', '#永久基本农田', '#生态保护红线', '#四川技术规范']}
            />
          </div>
        </motion.div>

        {/* Coordinate Display (bound to live map.viewState) */}
        <motion.div
          className="glass-light absolute bottom-4 left-6 z-10 flex items-center gap-3 rounded-lg border border-outline px-3 py-1.5 font-mono text-xs tabular-nums text-on-background/60"
          style={glassLightStyle}
          initial={false}
          animate={{
            opacity: uiVisible ? 1 : 0,
            y: uiVisible ? 0 : reduceMotion ? 4 : 8,
          }}
          transition={getLayerTransition(reduceMotion ? 0.04 : 0.2)}
        >
          <span>LNG {map.viewState.center[0].toFixed(4)}</span>
          <span className="text-on-background/25">|</span>
          <span>LAT {map.viewState.center[1].toFixed(4)}</span>
          <span className="text-on-background/25">|</span>
          <span>
            {map.viewMode === '3D'
              ? `ALT ${
                  map.viewState.height >= 1000
                    ? `${(map.viewState.height / 1000).toFixed(1)} km`
                    : `${Math.round(map.viewState.height)} m`
                }`
              : `Z ${map.viewState.zoom.toFixed(1)}`}
          </span>
          <span className="text-primary-container/75">WGS84</span>
        </motion.div>
      </main>

      {/* Built-in Standard Knowledge Base Drawer */}
      <KnowledgeBaseDrawer
        open={kbDrawerOpen}
        theme={theme}
        detailDrawerOpen={isDrawerOpen}
        onClose={() => setKbDrawerOpen(false)}
        onSelectDocumentId={doc.handleCitationClick}
      />

      {/* Details Drawer */}
      <AnimatePresence>
        {isDrawerOpen && selectedDocument && (
          <motion.section
            initial={{ x: '100%' }}
            animate={{ x: 0 }}
            exit={{ x: '100%' }}
            transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
            className="fixed right-6 top-20 bottom-6 w-[420px] z-[60] flex flex-col rounded-2xl border border-outline overflow-hidden"
            style={{
              background: 'var(--glass-bg)',
              ...drawerGlassStyle,
              boxShadow: theme === 'light' ? '0 12px 32px rgba(0,0,0,0.08)' : 'none',
            }}
          >
            {/* Details Drawer Header */}
            <div className="px-5 py-3.5 flex items-center justify-between shrink-0 border-b border-outline">
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={() => setIsDrawerOpen(false)}
                  aria-label="返回工作台"
                  className="w-8 h-8 rounded-lg flex items-center justify-center transition-colors bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/55 hover:text-on-background cursor-pointer"
                >
                  <ArrowLeft className="w-4 h-4" strokeWidth={1.5} />
                </button>
                <h3 className="text-sm font-medium font-headline text-on-background/90">标准详情</h3>
              </div>
              <button
                type="button"
                onClick={() => setIsDrawerOpen(false)}
                aria-label="关闭详情"
                className="w-8 h-8 rounded-lg flex items-center justify-center transition-colors bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/55 hover:text-on-background cursor-pointer"
              >
                <X className="w-4 h-4" strokeWidth={1.5} />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-6 space-y-6 no-scrollbar">
              <div className="space-y-4">
                <div className="flex items-start gap-4">
                  <div className="w-12 h-12 bg-primary-container/10 border border-primary-container/25 flex items-center justify-center rounded-xl shrink-0">
                    <FileText className="w-5 h-5 text-primary-container" strokeWidth={1.5} />
                  </div>
                  <div className="min-w-0">
                    <h2 className="text-lg font-medium text-on-background/95 leading-snug font-headline">{selectedDocument.metadata.title}</h2>
                    <p className="text-primary-container font-mono text-xs tabular-nums mt-1">{selectedDocument.id}</p>
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-4 py-5 border-y border-outline">
                  <div>
                    <p className="text-xs font-medium text-on-background/50 mb-1">文件类型</p>
                    <p className="text-sm text-on-background">{selectedDocument.file_type}</p>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-on-background/50 mb-1">文件大小</p>
                    <p className="text-sm font-mono tabular-nums text-on-background">
                      {selectedDocument.file_size > 1024 * 1024
                        ? `${(selectedDocument.file_size / (1024 * 1024)).toFixed(2)} MB`
                        : `${(selectedDocument.file_size / 1024).toFixed(2)} KB`}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-on-background/50 mb-1">上传时间</p>
                    <p className="text-sm font-mono tabular-nums text-on-background">
                      {new Date(selectedDocument.upload_time).toLocaleDateString('zh-CN')}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-on-background/50 mb-1">索引状态</p>
                    <span className={`inline-block px-2 py-0.5 rounded-md text-xs font-medium ${
                      isIndexedStatus(selectedDocument.indexing_status)
                        ? 'bg-emerald-500/12 text-emerald-600 dark:text-emerald-400'
                        : selectedDocument.indexing_status === 'failed'
                        ? 'bg-red-500/12 text-red-600 dark:text-red-400'
                        : 'bg-amber-500/12 text-amber-600 dark:text-amber-400'
                    }`}>
                      {indexingStatusLabel(selectedDocument.indexing_status)}
                    </span>
                  </div>
                </div>
              </div>

              {selectedDocument.spatial_metadata && (
                <div className="space-y-3">
                  <h4 className="text-xs font-medium text-on-background/60">空间信息</h4>
                  <div className="grid grid-cols-2 gap-4">
                    {selectedDocument.spatial_metadata.city && (
                      <div>
                        <p className="text-xs font-medium text-on-background/50 mb-1">城市</p>
                        <p className="text-sm text-on-background">{selectedDocument.spatial_metadata.city}</p>
                      </div>
                    )}
                    {selectedDocument.spatial_metadata.province && (
                      <div>
                        <p className="text-xs font-medium text-on-background/50 mb-1">省份</p>
                        <p className="text-sm text-on-background">{selectedDocument.spatial_metadata.province}</p>
                      </div>
                    )}
                  </div>
                </div>
              )}

              <div className="pt-2">
                {selectedDocument.access_url ? (
                  <a
                    href={selectedDocument.access_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="w-full bg-surface-container-highest border border-outline py-3 rounded-xl text-on-background text-sm font-medium hover:bg-surface-high transition-colors flex items-center justify-center gap-2"
                  >
                    <Download className="w-4 h-4 text-primary-container" strokeWidth={1.5} /> 下载标准文档
                  </a>
                ) : (
                  <button
                    type="button"
                    disabled
                    className="w-full bg-surface-container-highest border border-outline py-3 rounded-xl text-on-background text-sm font-medium opacity-50 cursor-not-allowed flex items-center justify-center gap-2"
                  >
                    <Download className="w-4 h-4 text-primary-container" strokeWidth={1.5} /> 文档锁定
                  </button>
                )}
              </div>
            </div>
          </motion.section>
        )}
      </AnimatePresence>
    </div>
  );
}
