import React, { useEffect, useState, useCallback, useMemo, useRef } from 'react';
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
} from 'lucide-react';
import { documentService, type DocumentListItem } from '../services/documentService';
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
  const requestSeqRef = useRef(0);

  const loadDocuments = useCallback(async (targetPage: number) => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const res = await documentService.getDocumentList(targetPage, PAGE_SIZE);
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
      return;
    }
    void loadDocuments(page);
  }, [open, page, loadDocuments]);

  useEffect(() => {
    if (!open || detailDrawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, detailDrawerOpen, onClose]);

  const filtered = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    if (!q) return documents;
    return documents.filter((item) => {
      const title = String(item.title || item.filename || '').toLowerCase();
      const id = String(item.id || '').toLowerCase();
      const fileType = String(item.file_type || '').toLowerCase();
      return title.includes(q) || id.includes(q) || fileType.includes(q);
    });
  }, [documents, keyword]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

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
          className="fixed left-4 top-20 bottom-6 w-[400px] max-w-[calc(100vw-2rem)] z-[55] flex flex-col rounded-2xl border border-outline overflow-hidden pointer-events-auto"
          style={{
            background: 'var(--glass-bg)',
            ...drawerGlassStyle,
            boxShadow: theme === 'light' ? '0 12px 32px rgba(0,0,0,0.08)' : 'none',
          }}
        >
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
                  共 {total} 份入库文档
                </p>
              </div>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => void loadDocuments(page)}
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

          {/* Search Bar */}
          <div className="px-5 pt-3.5 pb-2 shrink-0">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-on-background/40 pointer-events-none" strokeWidth={1.5} />
              <input
                type="text"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="筛选当前页标准名称 / 编号"
                className="w-full bg-surface-container/60 border border-outline rounded-lg pl-9 pr-8 py-2 text-xs text-on-background placeholder:text-on-background/40 outline-none focus:border-primary-container/50"
              />
              {keyword && (
                <button
                  type="button"
                  onClick={() => setKeyword('')}
                  aria-label="清除筛选词"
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
                <span className="text-xs">正在加载标准规范库…</span>
              </div>
            ) : filtered.length === 0 ? (
              <div className="py-12 px-4 text-center text-xs text-on-background/55 leading-relaxed">
                {keyword
                  ? `当前第 ${page} 页未匹配到“${keyword}”（共 ${total} 份 / ${totalPages} 页，请翻页查找或使用右侧对话全库检索）`
                  : '暂无入库文档'}
              </div>
            ) : (
              filtered.map((item) => {
                const displayTitle = item.title || item.filename || `文档 ${item.id}`;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => void onSelectDocumentId(String(item.id))}
                    className="w-full text-left rounded-xl p-3 bg-surface-container-low/70 hover:bg-surface-container border border-outline hover:border-primary-container/35 transition-colors cursor-pointer group space-y-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1 text-[11px] font-mono px-1.5 py-0.5 rounded bg-primary-container/10 text-primary-container border border-primary-container/20">
                        <FileText className="w-3 h-3" strokeWidth={1.5} />
                        {item.id}
                      </span>
                      <span className="text-[11px] font-mono uppercase text-on-background/45">
                        {item.file_type || 'DOC'}
                      </span>
                    </div>
                    <div className="text-xs font-medium text-on-background/90 group-hover:text-primary-container transition-colors leading-snug line-clamp-2">
                      {displayTitle}
                    </div>
                    {item.index_status && (
                      <div className="text-[11px] text-on-background/45">
                        索引状态：{item.index_status}
                      </div>
                    )}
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
        </motion.aside>
      )}
    </AnimatePresence>
  );
};
