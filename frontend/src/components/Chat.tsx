import React, { useState, useRef, useEffect, useCallback } from 'react';
import { motion } from 'motion/react';
import { Bot, Send, Mic, X, FileText, Paperclip, ShieldCheck, AlertCircle } from 'lucide-react';
import { cn } from '../lib/utils';
import { sanitizeClauseSummary } from './compliance/projectComplianceReview';
import { glassLightStyle } from '../lib/glass';
import { ChatMessage as ChatMessageType, Citation, Document } from '../types';
import type { AvailableVectorFile } from '../gis/contracts';
import LoadingIndicator from './LoadingIndicator';
import AnswerMarkdown from './AnswerMarkdown';
import { useAutoScroll } from '../hooks/useAutoScroll';
import { AgentProcess } from './agent/AgentProcess';
import { AgentTurnViewModel } from './agent/types';
import { SessionManager } from './SessionManager';
import type { AgentSessionSummary } from '../services/agentHistory';

export interface ChatProps {
  messages: ChatMessageType[];
  onSendMessage: (content: string) => Promise<void>;
  isLoading: boolean;
  activeTurn?: AgentTurnViewModel | null;
  onStopGeneration?: () => void;
  inputValue: string;
  onInputChange: (value: string) => void;
  onCitationClick?: (documentId: string) => Promise<void>;
  onVectorFilesSelected?: (files: File[]) => Promise<string>;
  onRemoveVectorFile?: (fileRef: string) => void;
  availableFiles?: AvailableVectorFile[];
  reviewerEnabled: boolean;
  onReviewerEnabledChange: (enabled: boolean) => void;
  sessions?: AgentSessionSummary[];
  activeSessionId?: string;
  sessionLoading?: boolean;
  onRefreshSessions?: () => Promise<void>;
  onCreateSession?: () => Promise<void>;
  onSelectSession?: (sessionId: string) => Promise<void>;
  onDeleteSession?: (sessionId: string) => Promise<void>;
  panelWidth?: number;
  disabled?: boolean;
  title?: string;
  status?: string;
  quickTags?: string[];
  headerAction?: React.ReactNode;
  className?: string;
}

const Chat: React.FC<ChatProps> = ({
  messages,
  onSendMessage,
  isLoading,
  activeTurn,
  onStopGeneration,
  inputValue,
  onInputChange,
  onCitationClick,
  onVectorFilesSelected,
  onRemoveVectorFile,
  availableFiles = [],
  reviewerEnabled,
  onReviewerEnabledChange,
  sessions = [],
  activeSessionId,
  sessionLoading = false,
  onRefreshSessions = async () => {},
  onCreateSession = async () => {},
  onSelectSession = async () => {},
  onDeleteSession = async () => {},
  panelWidth,
  disabled = false,
  title = 'Sentinel GeoAI',
  status = '模型就绪 · RAG 已同步',
  quickTags = ['#城镇开发边界', '#永久基本农田', '#生态保护红线', '#四川技术规范'],
  headerAction,
  className,
}) => {
  const inputRef = useRef<HTMLInputElement>(null);
  const vectorFileInputRef = useRef<HTMLInputElement>(null);
  const chatContainerRef = useRef<HTMLDivElement>(null);
  const processDisclosureRef = useRef(new Map<string, boolean>());
  const [vectorUploadError, setVectorUploadError] = useState<string | null>(null);
  const processKey = (turn: AgentTurnViewModel) => turn.turnId ? `${turn.sessionId || 'active'}:${turn.turnId}` : 'active';

  const { scrollToBottom, lockAutoScroll, unlockAutoScroll, isAutoScrollLocked } =
    useAutoScroll(chatContainerRef, { threshold: 50 });

  useEffect(() => {
    if (!isAutoScrollLocked) scrollToBottom({ behavior: 'smooth' });
  }, [messages, isAutoScrollLocked, scrollToBottom]);

  useEffect(() => {
    if (isLoading && !isAutoScrollLocked) scrollToBottom({ behavior: 'smooth' });
  }, [isLoading, activeTurn, isAutoScrollLocked, scrollToBottom]);

  const displayQuickTags = (quickTags && quickTags.length > 0)
    ? quickTags
    : [
        '#城镇开发边界',
        '#生态保护红线',
        '#空间拓扑分析',
        '#地质灾害预警',
      ];

  const handleSend = useCallback(async () => {
    if (!inputValue.trim() || isLoading || disabled) return;
    onInputChange('');
    const messageToSend = inputValue;
    requestAnimationFrame(() => {
      inputRef.current?.focus();
    });
    await onSendMessage(messageToSend);
  }, [inputValue, isLoading, disabled, onSendMessage, onInputChange]);

  const handleKeyDown = useCallback((e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); }
  }, [handleSend]);

  const handleScroll = useCallback(() => {
    if (!chatContainerRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = chatContainerRef.current;
    const isAtBottom = scrollHeight - scrollTop - clientHeight < 50;
    if (isAtBottom) unlockAutoScroll();
    else if (!isAutoScrollLocked) lockAutoScroll();
  }, [lockAutoScroll, unlockAutoScroll, isAutoScrollLocked]);

  const handleCitationClick = useCallback(async (citation: Citation) => {
    if (onCitationClick) await onCitationClick(citation.document_id);
  }, [onCitationClick]);

  const handleVectorFiles = useCallback(async (event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = '';
    if (!files.length || !onVectorFilesSelected) return;
    setVectorUploadError(null);
    try {
      const datasetName = await onVectorFilesSelected(files);
      if (!inputValue.trim()) {
        onInputChange(`导入数据集 ${datasetName}`);
      }
      requestAnimationFrame(() => inputRef.current?.focus());
    } catch (error) {
      setVectorUploadError(
        error instanceof Error && error.message.trim()
          ? error.message
          : '矢量文件格式无效，请检查后重试'
      );
    }
  }, [inputValue, onInputChange, onVectorFilesSelected]);

  return (
    <div
      className={cn('flex flex-col h-full min-h-0 overflow-hidden', className)}
      style={{ background: 'transparent' }}
    >
      {/* ── Header ── */}
      <div
        className="relative z-[100] px-4 py-3 flex items-center justify-between shrink-0 overflow-visible glass-light border-b border-outline"
        style={glassLightStyle}
      >
        <div className="flex items-center gap-3">
          {/* AI Avatar */}
          <div className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 bg-surface-container border border-outline">
            <Bot className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
          </div>
          <div>
            <h2 className="text-sm font-medium font-headline text-on-background">{title}</h2>
            <div className="flex items-center gap-1.5 mt-0.5">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
              <p className="text-xs text-on-background/60">{status}</p>
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {headerAction}
          <SessionManager
            sessions={sessions}
            activeSessionId={activeSessionId}
            disabled={isLoading || sessionLoading}
            loading={sessionLoading}
            panelWidth={panelWidth}
            onRefresh={onRefreshSessions}
            onCreate={onCreateSession}
            onSelect={onSelectSession}
            onDelete={onDeleteSession}
          />
        </div>
      </div>

      {/* ── Messages ── */}
      <div
        ref={chatContainerRef}
        onScroll={handleScroll}
        className="flex-1 min-h-0 overflow-y-auto no-scrollbar p-4 flex flex-col gap-4"
      >
        {messages.map(msg => (
          <ChatMessage key={msg.id} message={msg} onCitationClick={handleCitationClick}
            processExpanded={msg.metadata?.agent_turn ? processDisclosureRef.current.get(processKey(msg.metadata.agent_turn)) : undefined}
            onProcessExpandedChange={msg.metadata?.agent_turn ? (expanded) => processDisclosureRef.current.set(processKey(msg.metadata!.agent_turn!), expanded) : undefined}
          />
        ))}

        {isLoading && (
          <div className="flex min-w-0 max-w-full gap-3 items-start mr-6">
            <div className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 mt-0.5 bg-surface-container border border-outline">
              <Bot className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
            </div>
            <div className="min-w-0 flex-1 space-y-3">
              {activeTurn && <AgentProcess turn={activeTurn}
                defaultExpanded={processDisclosureRef.current.get(processKey(activeTurn))}
                onExpandedChange={(expanded) => processDisclosureRef.current.set(processKey(activeTurn), expanded)}
              />}
              <div className="rounded-xl p-4 text-sm bg-surface-container-low border border-outline border-l-2 border-l-primary-container">
                <LoadingIndicator text="GeoAI 正在检索空间规划标准" />
              </div>
              {onStopGeneration && (
                <button
                  type="button"
                  onClick={onStopGeneration}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors bg-red-500/10 hover:bg-red-500/15 text-red-600 dark:text-red-400 border border-red-500/25 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" strokeWidth={1.5} /> 停止生成
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* ── Input Area ── */}
      <div
        className="shrink-0 p-4 glass-light border-t border-outline"
        style={glassLightStyle}
      >
        {vectorUploadError && (
          <div
            role="alert"
            className="mb-2.5 flex items-start justify-between gap-2 rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-600 dark:text-red-400"
          >
            <div className="flex items-start gap-2 min-w-0">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={1.5} />
              <span className="break-words">{vectorUploadError}</span>
            </div>
            <button
              type="button"
              onClick={() => setVectorUploadError(null)}
              aria-label="关闭矢量上传错误提示"
              className="shrink-0 rounded p-0.5 hover:bg-red-500/15 transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" strokeWidth={1.5} />
            </button>
          </div>
        )}

        {availableFiles.length > 0 && (
          <div
            aria-label="已登记矢量数据集"
            className="mb-2.5 flex flex-wrap items-center gap-1.5"
          >
            {availableFiles.map((file) => (
              <span
                key={file.file_ref}
                title={`${file.name} (${file.format === 'geojson' ? 'GeoJSON' : 'Shapefile'}) · ${file.file_ref}`}
                className="inline-flex items-center gap-1.5 rounded-lg border border-outline bg-surface-container px-2 py-1 text-xs text-on-background/80 max-w-full"
              >
                <Paperclip className="w-3 h-3 text-primary-container shrink-0" strokeWidth={1.5} />
                <span className="truncate max-w-[160px] font-medium">{file.name}</span>
                <span className="rounded bg-primary-container/12 px-1 py-0.2 text-[10px] font-mono uppercase text-primary-container shrink-0">
                  {file.format === 'geojson' ? 'GeoJSON' : 'SHP'}
                </span>
                {onRemoveVectorFile && (
                  <button
                    type="button"
                    aria-label={`移除文件 ${file.name}`}
                    title={`移除 ${file.name}`}
                    onClick={() => onRemoveVectorFile(file.file_ref)}
                    className="ml-0.5 rounded p-0.5 text-on-background/45 hover:text-red-500 hover:bg-red-500/10 transition-colors cursor-pointer shrink-0"
                  >
                    <X className="w-3 h-3" strokeWidth={1.5} />
                  </button>
                )}
              </span>
            ))}
          </div>
        )}

        {/* Input */}
        <div className="relative">
          <input
            ref={vectorFileInputRef}
            type="file"
            accept=".geojson,.json,.zip,.shp,.dbf,.shx,.prj"
            multiple
            className="hidden"
            onChange={handleVectorFiles}
          />
          <input
            ref={inputRef}
            value={inputValue}
            onChange={e => onInputChange(e.target.value)}
            onKeyDown={handleKeyDown}
            className="w-full rounded-xl py-3 pl-11 pr-20 text-sm transition-colors outline-none bg-surface-variant/50 border border-outline text-on-background placeholder:text-on-background/40 focus:border-primary-container/50 focus:ring-2 focus:ring-primary-container/15"
            style={{ caretColor: '#f07040' }}
            placeholder="输入规划问题或空间指令"
            type="text"
            disabled={disabled}
          />
          {onVectorFilesSelected && (
            <button
              type="button"
              onClick={() => vectorFileInputRef.current?.click()}
              disabled={disabled || isLoading}
              className="absolute left-2 top-1/2 -translate-y-1/2 w-8 h-8 flex items-center justify-center rounded-lg transition-colors text-on-background/45 hover:text-primary-container disabled:opacity-40 cursor-pointer"
              title="登记 SHP / GeoJSON 到浏览器地图运行时"
              aria-label="上传矢量文件"
            >
              <Paperclip className="w-4 h-4" strokeWidth={1.5} />
            </button>
          )}
          <div className="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1">
            <button
              type="button"
              disabled
              aria-disabled="true"
              aria-label="语音输入（演示预留功能）"
              title="演示预留功能"
              className="w-7 h-7 flex items-center justify-center rounded-lg text-on-background/30 opacity-50 cursor-not-allowed"
            >
              <Mic className="w-4 h-4" strokeWidth={1.5} />
            </button>
            <motion.button
              type="button"
              aria-label="发送消息"
              onClick={handleSend}
              disabled={disabled || isLoading || !inputValue.trim()}
              whileTap={{ scale: 0.97 }}
              className={cn(
                'w-8 h-8 rounded-lg flex items-center justify-center transition-colors cursor-pointer disabled:cursor-not-allowed',
                inputValue.trim()
                  ? 'bg-primary-container text-on-primary-fixed hover:brightness-105'
                  : 'bg-primary-container/12 text-primary-container/45'
              )}
            >
              <Send className="w-4 h-4" strokeWidth={1.5} />
            </motion.button>
          </div>
        </div>

        <div className="mt-3 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <ShieldCheck className="w-4 h-4 text-on-background/50 shrink-0" strokeWidth={1.5} />
            <span className="text-xs text-on-background/65">证据审查 Reviewer</span>
            <span className="text-xs text-on-background/40">仅审查知识答案</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={reviewerEnabled}
            aria-label="证据审查 Reviewer"
            onClick={() => onReviewerEnabledChange(!reviewerEnabled)}
            disabled={disabled || isLoading}
            className={cn(
              'relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:opacity-40 cursor-pointer',
              reviewerEnabled
                ? 'bg-primary-container/25 border-primary-container/40'
                : 'bg-on-background/10 border-outline'
            )}
          >
            <span
              className={cn(
                'absolute top-0.5 left-0 h-3.5 w-3.5 rounded-full transition-transform duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                reviewerEnabled
                  ? 'translate-x-[18px] bg-primary-container'
                  : 'translate-x-[2px] bg-on-background/45'
              )}
            />
          </button>
        </div>

        {/* Quick Tags */}
        <div className="mt-3 flex flex-wrap gap-1.5">
          {displayQuickTags.map(tag => (
            <button
              type="button"
              key={tag}
              onClick={() => onInputChange(tag.replace(/^#/, ''))}
              className="shrink-0 px-2.5 py-1 rounded-lg text-xs font-medium transition-colors whitespace-nowrap bg-surface-container border border-outline text-on-background/70 hover:text-on-background hover:border-primary-container/35 cursor-pointer"
            >{tag}</button>
          ))}
        </div>
      </div>
    </div>
  );
};

// ── ChatMessage sub-component ──
interface ChatMessageProps {
  message: ChatMessageType;
  onCitationClick?: (citation: Citation) => void;
  processExpanded?: boolean;
  onProcessExpandedChange?: (expanded: boolean) => void;
}

const ChatMessage: React.FC<ChatMessageProps> = ({ message, onCitationClick, processExpanded, onProcessExpandedChange }) => {
  const isUser = message.role === 'user';
  return (
    <div
      className={cn(
        'flex min-w-0 max-w-full transition-opacity duration-200',
        isUser ? 'justify-end ml-9' : 'gap-3 items-start mr-6'
      )}
    >
      {/* AI avatar */}
      {!isUser && (
        <div className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 mt-0.5 bg-surface-container border border-outline">
          <Bot className="w-4 h-4 text-on-background/60" strokeWidth={1.5} />
        </div>
      )}

      <div className="min-w-0 flex-1 space-y-2.5">
        {/* Agent Process Timeline */}
        {!isUser && message.metadata?.agent_turn && (
          <AgentProcess
            turn={message.metadata.agent_turn}
            defaultExpanded={processExpanded}
            onExpandedChange={onProcessExpandedChange}
          />
        )}

        {/* Bubble */}
        <div
          className={cn(
            'max-w-full overflow-hidden text-sm leading-relaxed p-4 border break-words transition-colors',
            isUser
              ? 'rounded-xl bg-primary-container/10 border-primary-container/25 text-on-background'
              : 'rounded-xl bg-surface-container-low border-outline text-on-background/90'
          )}
        >
          {!isUser ? (
            <AnswerMarkdown key={message.id} content={message.content} />
          ) : (
            message.content
          )}
        </div>

        {/* Timestamp */}
        <p
          className={cn(
            'text-xs font-mono tabular-nums mt-1 text-on-background/45 px-1',
            isUser ? 'text-right' : 'text-left'
          )}
        >
          {new Date(message.timestamp).toLocaleTimeString('zh-CN', {
            hour: '2-digit',
            minute: '2-digit',
          })}
        </p>

        {/* Citations */}
        {message.metadata?.citations && message.metadata.citations.length > 0 && (
          <div className="space-y-2 mt-2 pt-1">
            <div className="flex items-center gap-1.5 px-0.5 text-xs font-medium text-on-background/55">
              <FileText className="w-4 h-4 text-on-background/55" strokeWidth={1.5} />
              <span>参考资料与溯源</span>
            </div>
            {message.metadata.citations.map((citation, idx) => (
              <div
                key={idx}
                onClick={() => onCitationClick?.(citation)}
                className="group rounded-xl p-3 cursor-pointer transition-colors bg-surface-container-low hover:bg-surface-container border border-outline hover:border-primary-container/35"
              >
                <div className="flex justify-between items-center mb-1.5 gap-2">
                  <span className="text-xs font-medium px-2 py-0.5 rounded-md font-mono bg-primary-container/10 border border-primary-container/20 text-primary-container">
                    {citation.document_id}
                  </span>
                  <span className="text-xs font-mono tabular-nums text-on-background/55">
                    {(citation.confidence * 100).toFixed(1)}% 匹配
                  </span>
                </div>
                <h4 className="text-sm font-medium mb-1 text-on-background/90 group-hover:text-primary-container transition-colors leading-snug">
                  {citation.title}
                </h4>
                <p className="text-xs line-clamp-2 text-on-background/55 leading-relaxed">
                  {sanitizeClauseSummary(citation.excerpt)}
                </p>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export default Chat;
