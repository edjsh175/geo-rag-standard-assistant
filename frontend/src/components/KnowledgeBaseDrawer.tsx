import React, { useEffect, useState, useCallback, useRef } from 'react';
import { motion, AnimatePresence } from 'motion/react';
import {
  BookOpen,
  Search,
  X,
  FileText,
  RotateCcw,
  ChevronLeft,
  ChevronRight,
  LoaderCircle,
  ArrowLeft,
  Download,
  ExternalLink,
  Copy,
  Check,
  Layers,
} from 'lucide-react';
import {
  documentService,
  type DocumentDetail,
  type DocumentListItem,
} from '../services/documentService';
import { drawerGlassStyle } from '../lib/glass';
import { cn } from '../lib/utils';

export interface KnowledgeBaseDrawerProps {
  open: boolean;
  theme: 'dark' | 'light';
  detailDrawerOpen?: boolean;
  onClose: () => void;
  onSelectDocumentId: (docId: string) => void | Promise<void>;
}

const PAGE_SIZE = 20;
const SEARCH_DEBOUNCE_MS = 300;

const asRecord = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

const asString = (value: unknown): string | undefined =>
  typeof value === 'string' && value.trim().length > 0 ? value.trim() : undefined;

const asNonNegativeInt = (value: unknown): number | undefined => {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 0) {
    return Math.trunc(value);
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed) && parsed >= 0) {
      return Math.trunc(parsed);
    }
  }
  return undefined;
};

export const extractDocumentStandardCode = (
  detail?: DocumentDetail | null,
  listItem?: DocumentListItem | null,
): string | undefined => {
  const detailMeta = asRecord(detail?.metadata);
  const detailCustom = asRecord(detailMeta.custom_fields);
  const itemMeta = asRecord(listItem?.metadata);
  return (
    asString(detail?.standard_info?.code) ??
    asString(detailMeta.standard_code) ??
    asString(detailCustom.standard_code) ??
    asString(itemMeta.standard_code)
  );
};

export const extractDocumentChunkCount = (
  detail?: DocumentDetail | null,
  listItem?: DocumentListItem | null,
): number | undefined => {
  const detailMeta = asRecord(detail?.metadata);
  const detailCustom = asRecord(detailMeta.custom_fields);
  const itemMeta = asRecord(listItem?.metadata);
  const explicit =
    asNonNegativeInt(detailMeta.chunk_count) ??
    asNonNegativeInt(detailCustom.chunk_count) ??
    asNonNegativeInt(listItem?.chunk_count) ??
    asNonNegativeInt(itemMeta.chunk_count);
  if (explicit !== undefined && explicit > 0) {
    return explicit;
  }
  const chunksArr = detailMeta.policy_chunks ?? detailMeta.chunks;
  if (Array.isArray(chunksArr) && chunksArr.length > 0) {
    return chunksArr.length;
  }
  return explicit;
};

export const extractPolicyClauseBlocks = (detail?: DocumentDetail | null): string[] => {
  if (!detail) return [];
  const meta = asRecord(detail.metadata);
  const rawChunks = meta.policy_chunks ?? meta.chunks;
  if (Array.isArray(rawChunks) && rawChunks.length > 0) {
    const blocks = rawChunks
      .map((entry) => {
        if (typeof entry === 'string') return entry.trim();
        const rec = asRecord(entry);
        const heading = asString(rec.section_title) ?? asString(rec.title);
        const body = asString(rec.content) ?? asString(rec.text);
        if (heading && body) return `${heading}\n${body}`;
        return body ?? heading ?? '';
      })
      .filter((text) => text.length > 0);
    if (blocks.length > 0) return blocks;
  }

  const content = (detail.content || '').trim();
  if (content) {
    const splitByDivider = content
      .split(/\n\s*(?:---+|\*\*\*+)\s*\n/)
      .map((part) => part.trim())
      .filter((part) => part.length > 0);
    return splitByDivider.length > 0 ? splitByDivider : [content];
  }

  const fallbackDesc = asString(meta.description);
  return fallbackDesc ? [fallbackDesc] : [];
};

const formatDateLabel = (raw?: string | null): string | undefined => {
  if (!raw) return undefined;
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleDateString('zh-CN');
};

export const KnowledgeBaseDrawer: React.FC<KnowledgeBaseDrawerProps> = ({
  open,
  theme,
  detailDrawerOpen = false,
  onClose,
  onSelectDocumentId,
}) => {
  const [documents, setDocuments] = useState<DocumentListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [keyword, setKeyword] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const requestSeqRef = useRef(0);

  // Inline standard detail view (renders real policy_chunks content)
  const [selectedItem, setSelectedItem] = useState<DocumentListItem | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<DocumentDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [copiedClauses, setCopiedClauses] = useState(false);
  const detailRequestSeqRef = useRef(0);

  // Debounce full-library search keyword; clearing immediately restores paginated list
  useEffect(() => {
    const trimmed = keyword.trim();
    if (!trimmed) {
      setDebouncedQuery('');
      setPage(1);
      return;
    }
    const timer = window.setTimeout(() => {
      setDebouncedQuery(trimmed);
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [keyword]);

  const loadDocuments = useCallback(async (targetPage: number, query: string) => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const filters = query ? { q: query } : undefined;
      const res = await documentService.getDocumentList(targetPage, PAGE_SIZE, filters);
      if (seq !== requestSeqRef.current) return;
      setDocuments(res.documents);
      setTotal(res.total);
    } catch {
      if (seq !== requestSeqRef.current) return;
      setLoadError('加载标准规范列表失败，请稍后重试。');
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      setKeyword('');
      setDebouncedQuery('');
      setPage(1);
      setSelectedItem(null);
      setSelectedDetail(null);
      setDetailError(null);
      setCopiedClauses(false);
      return;
    }
    void loadDocuments(page, debouncedQuery);
  }, [open, page, debouncedQuery, loadDocuments]);

  const handleOpenDetail = useCallback(async (item: DocumentListItem) => {
    const seq = ++detailRequestSeqRef.current;
    setSelectedItem(item);
    setSelectedDetail(null);
    setDetailError(null);
    setCopiedClauses(false);
    setDetailLoading(true);
    try {
      const detail = await documentService.getDocumentById(String(item.id));
      if (seq !== detailRequestSeqRef.current) return;
      if (!detail) {
        setDetailError('未获取到该标准规范的条款详情，请稍后重试。');
      } else {
        setSelectedDetail(detail);
      }
    } catch {
      if (seq !== detailRequestSeqRef.current) return;
      setDetailError('加载标准条款正文失败，请稍后重试。');
    } finally {
      if (seq === detailRequestSeqRef.current) {
        setDetailLoading(false);
      }
    }
  }, []);

  const handleBackToList = useCallback(() => {
    detailRequestSeqRef.current += 1;
    setSelectedItem(null);
    setSelectedDetail(null);
    setDetailError(null);
    setDetailLoading(false);
    setCopiedClauses(false);
  }, []);

  useEffect(() => {
    if (!open || detailDrawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (selectedItem) {
        handleBackToList();
      } else {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, detailDrawerOpen, selectedItem, handleBackToList, onClose]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const isSearchMode = debouncedQuery.length > 0;
  const activeStandardCode = extractDocumentStandardCode(selectedDetail, selectedItem);
  const activeChunkCount = extractDocumentChunkCount(selectedDetail, selectedItem);
  const clauseBlocks = extractPolicyClauseBlocks(selectedDetail);
  const detailMeta = asRecord(selectedDetail?.metadata);
  const draftUnit =
    asString(selectedDetail?.standard_info?.draft_unit) ??
    asString(detailMeta.release_unit) ??
    asString(asRecord(selectedItem?.metadata).release_unit);
  const standardStatus =
    asString(selectedDetail?.standard_info?.status) ??
    asString(detailMeta.standard_status) ??
    asString(asRecord(selectedItem?.metadata).standard_status);
  const implementDate = formatDateLabel(selectedDetail?.standard_info?.implement_date);

  const handleCopyClauses = async () => {
    if (clauseBlocks.length === 0 || typeof navigator === 'undefined' || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(clauseBlocks.join('\n\n---\n\n'));
      setCopiedClauses(true);
      window.setTimeout(() => setCopiedClauses(false), 2000);
    } catch {
      // ignore clipboard permission denial
    }
  };

  return (
    <AnimatePresence>
      {open && (
        <motion.aside
          role="dialog"
          aria-label="标准规范知识库"
          initial={{ x: '-100%', opacity: 0.8 }}
          animate={{ x: 0, opacity: 1 }}
          exit={{ x: '-100%', opacity: 0.8 }}
          transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
          className="fixed left-4 top-20 bottom-6 w-[430px] max-w-[calc(100vw-2rem)] z-[55] flex flex-col rounded-2xl border border-outline overflow-hidden pointer-events-auto"
          style={{
            background: 'var(--glass-bg)',
            ...drawerGlassStyle,
            boxShadow: theme === 'light' ? '0 12px 32px rgba(0,0,0,0.08)' : 'none',
          }}
        >
          {selectedItem ? (
            /* ==================== Inline Standard Clause Detail View ==================== */
            <>
              <div className="px-5 py-3.5 flex items-center justify-between shrink-0 border-b border-outline">
                <div className="flex items-center gap-2.5 min-w-0">
                  <button
                    type="button"
                    onClick={handleBackToList}
                    aria-label="返回标准列表"
                    title="返回列表"
                    className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/65 hover:text-on-background cursor-pointer shrink-0"
                  >
                    <ArrowLeft className="w-4 h-4" strokeWidth={1.5} />
                  </button>
                  <div className="min-w-0">
                    <h3 className="text-sm font-medium font-headline text-on-background truncate">
                      标准条款详情
                    </h3>
                    <p className="text-xs font-mono text-on-background/50 truncate">
                      {activeStandardCode || selectedItem.id}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="关闭知识库面板"
                  title="关闭"
                  className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/60 cursor-pointer shrink-0"
                >
                  <X className="w-4 h-4" strokeWidth={1.5} />
                </button>
              </div>

              <div className="flex-1 min-h-0 flex flex-col overflow-hidden px-5 py-4 space-y-3">
                {/* Metadata Header Card */}
                <div className="rounded-xl p-3.5 bg-surface-container-low/75 border border-outline space-y-2.5 shrink-0">
                  <h4 className="text-sm font-medium text-on-background leading-snug">
                    {selectedDetail?.title || selectedItem.title || selectedItem.filename || selectedItem.id}
                  </h4>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {activeStandardCode && (
                      <span
                        data-testid="kb-detail-standard-code"
                        className="inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded-md bg-primary-container/12 text-primary-container border border-primary-container/25"
                      >
                        <FileText className="w-3 h-3" strokeWidth={1.5} />
                        {activeStandardCode}
                      </span>
                    )}
                    {activeChunkCount !== undefined && (
                      <span
                        data-testid="kb-detail-chunk-count"
                        className="inline-flex items-center gap-1 text-[11px] font-mono tabular-nums px-2 py-0.5 rounded-md bg-on-background/6 text-on-background/75 border border-outline"
                      >
                        <Layers className="w-3 h-3" strokeWidth={1.5} />
                        {activeChunkCount} 条款切片
                      </span>
                    )}
                    {standardStatus && (
                      <span className="text-[11px] px-2 py-0.5 rounded-md bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
                        {standardStatus}
                      </span>
                    )}
                    <span className="text-[11px] font-mono text-on-background/45">
                      ID: {selectedItem.id}
                    </span>
                  </div>
                  {(draftUnit || implementDate) && (
                    <div className="grid grid-cols-2 gap-2 pt-2 border-t border-outline/60 text-[11px]">
                      {draftUnit && (
                        <div className="min-w-0">
                          <span className="text-on-background/45 block">发布 / 起草单位</span>
                          <span className="text-on-background/80 truncate block" title={draftUnit}>
                            {draftUnit}
                          </span>
                        </div>
                      )}
                      {implementDate && (
                        <div className="min-w-0">
                          <span className="text-on-background/45 block">实施日期</span>
                          <span className="font-mono tabular-nums text-on-background/80 block">
                            {implementDate}
                          </span>
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {/* Scrollable policy_chunks Clause Body */}
                <div className="flex-1 min-h-0 flex flex-col rounded-xl bg-surface-container-low/65 border border-outline overflow-hidden">
                  <div className="px-3.5 py-2 flex items-center justify-between border-b border-outline/70 shrink-0">
                    <span className="text-xs font-medium text-on-background/70">
                      标准条款正文（policy_chunks）
                    </span>
                    {clauseBlocks.length > 0 && (
                      <button
                        type="button"
                        onClick={() => void handleCopyClauses()}
                        className="inline-flex items-center gap-1 text-[11px] text-on-background/55 hover:text-primary-container transition-colors cursor-pointer"
                      >
                        {copiedClauses ? (
                          <>
                            <Check className="w-3.5 h-3.5 text-emerald-500" strokeWidth={1.5} />
                            <span className="text-emerald-500">已复制</span>
                          </>
                        ) : (
                          <>
                            <Copy className="w-3.5 h-3.5" strokeWidth={1.5} />
                            <span>复制正文</span>
                          </>
                        )}
                      </button>
                    )}
                  </div>

                  <div
                    data-testid="kb-clause-content"
                    className="flex-1 min-h-0 overflow-y-auto px-3.5 py-3 space-y-3"
                  >
                    {detailLoading ? (
                      <div className="py-12 flex flex-col items-center justify-center gap-2 text-on-background/50">
                        <LoaderCircle className="w-5 h-5 animate-spin text-primary-container" />
                        <span className="text-xs">正在加载条款正文…</span>
                      </div>
                    ) : detailError ? (
                      <div className="py-10 text-center space-y-2">
                        <p className="text-xs text-red-500">{detailError}</p>
                        <button
                          type="button"
                          onClick={() => void handleOpenDetail(selectedItem)}
                          className="text-xs px-3 py-1 rounded-lg bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/80 cursor-pointer"
                        >
                          重试加载
                        </button>
                      </div>
                    ) : clauseBlocks.length === 0 ? (
                      <div className="py-10 text-center text-xs text-on-background/50 leading-relaxed">
                        该标准暂未收录可展示的条文切片正文，您可下载原始文档或通过右侧对话检索相关规定。
                      </div>
                    ) : (
                      clauseBlocks.map((block, idx) => (
                        <article
                          key={idx}
                          className={cn(
                            'rounded-lg p-3 bg-on-background/[0.025] border border-outline/60 space-y-1.5',
                          )}
                        >
                          {clauseBlocks.length > 1 && (
                            <div className="text-[10px] font-mono tabular-nums text-on-background/45">
                              条款片段 #{idx + 1}
                            </div>
                          )}
                          <pre className="m-0 font-mono text-xs leading-6 text-on-background/85 whitespace-pre-wrap break-words">
                            {block}
                          </pre>
                        </article>
                      ))
                    )}
                  </div>
                </div>
              </div>

              {/* Detail Footer Actions */}
              <div className="px-5 py-3 shrink-0 border-t border-outline flex items-center gap-2">
                {selectedDetail?.download_available && selectedDetail.download_url && (
                  <a
                    href={selectedDetail.download_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-primary-container/12 hover:bg-primary-container/20 text-primary-container border border-primary-container/30 transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" strokeWidth={1.5} />
                    <span>下载原文</span>
                  </a>
                )}
                <button
                  type="button"
                  onClick={() => void onSelectDocumentId(String(selectedItem.id))}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-on-background/5 hover:bg-on-background/10 text-on-background/80 border border-outline transition-colors cursor-pointer"
                >
                  <ExternalLink className="w-3.5 h-3.5" strokeWidth={1.5} />
                  <span>设为对话引用文档</span>
                </button>
              </div>
            </>
          ) : (
            /* ==================== Document List & Full-Library Search View ==================== */
            <>
              {/* Header */}
              <div className="px-5 py-3.5 flex items-center justify-between shrink-0 border-b border-outline">
                <div className="flex items-center gap-2.5 min-w-0">
                  <div className="w-8 h-8 rounded-lg flex items-center justify-center bg-primary-container/12 border border-primary-container/25 shrink-0">
                    <BookOpen className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-medium font-headline text-on-background truncate">
                      标准规范知识库
                    </h3>
                    <p className="text-xs font-mono tabular-nums text-on-background/50">
                      {isSearchMode ? `全库匹配 ${total} 份规范` : `共 ${total} 份入库文档`}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => void loadDocuments(page, debouncedQuery)}
                    disabled={loading}
                    aria-label="刷新知识库列表"
                    title="刷新"
                    className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/60 cursor-pointer disabled:opacity-40"
                  >
                    <RotateCcw className={cn('w-4 h-4', loading && 'animate-spin text-primary-container')} strokeWidth={1.5} />
                  </button>
                  <button
                    type="button"
                    onClick={onClose}
                    aria-label="关闭知识库面板"
                    title="关闭"
                    className="w-8 h-8 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline text-on-background/60 cursor-pointer"
                  >
                    <X className="w-4 h-4" strokeWidth={1.5} />
                  </button>
                </div>
              </div>

              {/* Full-Library Search Bar */}
              <div className="px-5 pt-3.5 pb-2 shrink-0">
                <div className="relative">
                  <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-on-background/40 pointer-events-none" strokeWidth={1.5} />
                  <input
                    type="text"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                    placeholder="全库检索标准名称 / 编号 / 关键词"
                    aria-label="全库检索标准规范"
                    className="w-full bg-surface-container/60 border border-outline rounded-lg pl-9 pr-8 py-2 text-xs text-on-background placeholder:text-on-background/40 outline-none focus:border-primary-container/50"
                  />
                  {keyword && (
                    <button
                      type="button"
                      onClick={() => setKeyword('')}
                      aria-label="清除搜索词"
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-on-background/45 hover:text-on-background cursor-pointer"
                    >
                      <X className="w-3.5 h-3.5" strokeWidth={1.5} />
                    </button>
                  )}
                </div>
              </div>

              {/* Document List */}
              <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar px-5 py-2 space-y-2">
                {loadError ? (
                  <div className="py-12 text-center text-xs text-red-500">{loadError}</div>
                ) : loading && documents.length === 0 ? (
                  <div className="py-16 flex flex-col items-center justify-center gap-2 text-on-background/50">
                    <LoaderCircle className="w-5 h-5 animate-spin text-primary-container" />
                    <span className="text-xs">
                      {isSearchMode ? '正在全库检索标准规范…' : '正在加载标准规范库…'}
                    </span>
                  </div>
                ) : documents.length === 0 ? (
                  <div className="py-12 px-4 text-center text-xs text-on-background/55 leading-relaxed">
                    {isSearchMode
                      ? `全库未检索到与“${debouncedQuery}”匹配的标准规范，请尝试更换编号或关键词`
                      : '暂无入库文档'}
                  </div>
                ) : (
                  documents.map((item) => {
                    const displayTitle = item.title || item.filename || `文档 ${item.id}`;
                    const stdCode = extractDocumentStandardCode(null, item);
                    const chunkCount = extractDocumentChunkCount(null, item);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => void handleOpenDetail(item)}
                        className="w-full text-left rounded-xl p-3 bg-surface-container-low/70 hover:bg-surface-container border border-outline hover:border-primary-container/35 transition-colors cursor-pointer group space-y-1.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1 text-[11px] font-mono px-1.5 py-0.5 rounded bg-primary-container/10 text-primary-container border border-primary-container/20 max-w-[75%] truncate">
                            <FileText className="w-3 h-3 shrink-0" strokeWidth={1.5} />
                            <span className="truncate">{stdCode || item.id}</span>
                          </span>
                          <span className="text-[11px] font-mono uppercase text-on-background/45 shrink-0">
                            {item.file_type || 'DOC'}
                          </span>
                        </div>
                        <div className="text-xs font-medium text-on-background/90 group-hover:text-primary-container transition-colors leading-snug line-clamp-2">
                          {displayTitle}
                        </div>
                        <div className="flex items-center justify-between gap-2 text-[11px] text-on-background/45">
                          <span>
                            {item.index_status ? `索引状态：${item.index_status}` : item.id}
                          </span>
                          {chunkCount !== undefined && chunkCount > 0 && (
                            <span className="font-mono tabular-nums">{chunkCount} 切片</span>
                          )}
                        </div>
                      </button>
                    );
                  })
                )}
              </div>

              {/* Pagination Footer */}
              <div className="px-5 py-3 shrink-0 border-t border-outline flex items-center justify-between text-xs text-on-background/60">
                <span className="font-mono tabular-nums">
                  第 {page} / {totalPages} 页
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={page <= 1 || loading}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    aria-label="上一页"
                    className="w-7 h-7 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline disabled:opacity-35 cursor-pointer"
                  >
                    <ChevronLeft className="w-4 h-4" strokeWidth={1.5} />
                  </button>
                  <button
                    type="button"
                    disabled={page >= totalPages || loading}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    aria-label="下一页"
                    className="w-7 h-7 rounded-lg flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 border border-outline disabled:opacity-35 cursor-pointer"
                  >
                    <ChevronRight className="w-4 h-4" strokeWidth={1.5} />
                  </button>
                </div>
              </div>
            </>
          )}
        </motion.aside>
      )}
    </AnimatePresence>
  );
};
