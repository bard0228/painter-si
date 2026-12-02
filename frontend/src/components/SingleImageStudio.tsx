import React, { useEffect, useMemo, useState } from 'react';
import type { User } from 'firebase/auth';
import { isFirebaseConfigured } from '../config/firebase';
import { subscribeStylePresets } from '../services/stylePresetService';
import {
  deleteDriveMediaFiles,
  deleteRenderJob,
  fetchRenderJobsOnce,
  submitImageEditJob,
  subscribeRenderJobs,
  submitSingleImageRenderJob,
} from '../services/renderJobService';
import type { GatewayConfig, RenderJob, StylePreset } from '../types/domain';
import {
  ANIME_CHECKPOINT,
  FLUX_CHECKPOINT,
  REALISTIC_CHECKPOINT,
} from '../data/defaultStylePresets';
import {
  DEFAULT_OPENROUTER_MODEL,
  getSavedOpenRouterApiKey,
  getSavedOpenRouterModel,
  saveOpenRouterApiKey,
  saveOpenRouterModel,
  translatePromptToEnglish,
} from '../services/promptTranslator';
import { ArchSelect } from './ArchSelect';
import { ConfirmDialog } from './ConfirmDialog';
import { ImageEditModal } from './ImageEditModal';
import { ReferenceImagesPicker, type ReferenceMode } from './ReferenceImagesPicker';

interface SingleImageStudioProps {
  user: User | null;
  gatewayConfig: GatewayConfig | null;
}

const ASPECT_RATIOS = [
  { id: '1:1', portrait: '1024×1024', landscape: '1024×1024' },
  { id: '3:4', portrait: '896×1152', landscape: '1152×896' },
  { id: '2:3', portrait: '832×1216', landscape: '1216×832' },
  { id: '9:16', portrait: '768×1344', landscape: '1344×768' },
] as const;

export const SingleImageStudio: React.FC<SingleImageStudioProps> = ({
  user,
  gatewayConfig,
}) => {
  const useCloud = Boolean(user && isFirebaseConfigured);
  const [presets, setPresets] = useState<StylePreset[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>('');
  const [checkpointOverride, setCheckpointOverride] = useState<string>('');
  const [prompt, setPrompt] = useState('');
  const [aspectRatio, setAspectRatio] = useState<string>('1:1');
  const [orientation, setOrientation] = useState<'portrait' | 'landscape'>('portrait');
  const [refImages, setRefImages] = useState<string[]>([]);
  const [refMode, setRefMode] = useState<ReferenceMode>('face');
  const [refWeight, setRefWeight] = useState<number>(0.75);
  const [jobs, setJobs] = useState<RenderJob[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<RenderJob | null>(null);
  const [deleteFromDrive, setDeleteFromDrive] = useState(false);
  const [editingJob, setEditingJob] = useState<RenderJob | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showTranslatorConfig, setShowTranslatorConfig] = useState(false);
  const [openRouterKey, setOpenRouterKey] = useState(() => getSavedOpenRouterApiKey());
  const [openRouterModel, setOpenRouterModel] = useState(() => getSavedOpenRouterModel());
  const [translationWarning, setTranslationWarning] = useState<string | null>(null);

  useEffect(() => {
    const unsub = subscribeStylePresets(
      useCloud,
      (items) => {
        const imgs = items.filter((p) => p.type === 'image');
        setPresets(imgs);
        if (imgs.length > 0 && !imgs.some((p) => p.id === selectedPresetId)) {
          setSelectedPresetId(imgs[0].id);
        }
      },
      (err) => setError(`讀取風格失敗：${err.message}`)
    );
    return () => unsub();
  }, [useCloud, selectedPresetId]);

  useEffect(() => {
    const unsub = subscribeRenderJobs(
      useCloud,
      (items) => setJobs(items.filter((j) => j.kind === 'single_image')),
      (err) => setError(`讀取算圖紀錄失敗：${err.message}`)
    );

    const syncOnResume = () => {
      if (document.visibilityState === 'visible') {
        void fetchRenderJobsOnce(useCloud)
          .then((items) => setJobs(items.filter((j) => j.kind === 'single_image')))
          .catch(() => {});
      }
    };

    document.addEventListener('visibilitychange', syncOnResume);
    window.addEventListener('focus', syncOnResume);
    window.addEventListener('online', syncOnResume);

    return () => {
      unsub();
      document.removeEventListener('visibilitychange', syncOnResume);
      window.removeEventListener('focus', syncOnResume);
      window.removeEventListener('online', syncOnResume);
    };
  }, [useCloud]);

  const selectedPreset = useMemo(
    () => presets.find((p) => p.id === selectedPresetId) || presets[0] || null,
    [presets, selectedPresetId]
  );

  const activeResolution = useMemo(() => {
    const found = ASPECT_RATIOS.find((r) => r.id === aspectRatio) || ASPECT_RATIOS[0];
    return orientation === 'landscape' ? found.landscape : found.portrait;
  }, [aspectRatio, orientation]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim()) {
      setError('請輸入畫面提示詞');
      return;
    }
    if (!selectedPreset) {
      setError('請先於 [ 02 ] 建立或匯入圖片 StylePreset');
      return;
    }
    if (useCloud && !gatewayConfig?.url) {
      setError('Colab BackendGateway 尚未連線，無法送出雲端算圖任務');
      return;
    }

    setSubmitting(true);
    setError(null);
    setStatusMsg(null);
    try {
      const { englishPrompt, translated, provider, modelUsed, warningMessage } =
        await translatePromptToEnglish(prompt);
      if (warningMessage) {
        setTranslationWarning(warningMessage);
      } else if (provider === 'openrouter') {
        setTranslationWarning(null);
      }
      if (translated) {
        const prefix =
          provider === 'openrouter'
            ? `本次由 OpenRouter 翻譯（${modelUsed || openRouterModel || DEFAULT_OPENROUTER_MODEL}）`
            : provider === 'gemini'
              ? '本次由 Gemini 翻譯'
              : provider === 'mymemory'
                ? '本次由免費備援翻譯'
                : '已自動翻譯為英文提示詞';
        setStatusMsg(`${prefix}：${englishPrompt}`);
      }
      const effectivePreset: StylePreset = checkpointOverride
        ? { ...selectedPreset, checkpointName: checkpointOverride }
        : selectedPreset;
      const created = await submitSingleImageRenderJob({
        useCloud,
        gatewayUrl: gatewayConfig?.url,
        user,
        prompt: englishPrompt,
        stylePreset: effectivePreset,
        aspectRatio,
        orientation,
        referenceImages: refImages,
        referenceMode: refMode,
        referenceWeight: refWeight,
      });
      if (!useCloud) {
        setJobs((prev) => [created, ...prev]);
      }
      setPrompt('');
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleEditSubmit = async (payload: {
    sourceJob: RenderJob;
    prompt: string;
    stylePreset: StylePreset;
    denoise: number;
    maskBase64: string | null;
    translationNotice?: string | null;
    translationWarning?: string | null;
  }) => {
    if (useCloud && !gatewayConfig?.url) {
      throw new Error('Colab BackendGateway 尚未連線，無法送出改圖任務');
    }
    if (payload.translationWarning) {
      setTranslationWarning(payload.translationWarning);
    } else if (payload.translationNotice?.startsWith('本次由 OpenRouter 翻譯')) {
      setTranslationWarning(null);
    }
    const created = await submitImageEditJob({
      useCloud,
      gatewayUrl: gatewayConfig?.url,
      user,
      sourceJob: payload.sourceJob,
      prompt: payload.prompt,
      stylePreset: payload.stylePreset,
      denoise: payload.denoise,
      maskBase64: payload.maskBase64,
    });
    if (!useCloud) {
      setJobs((prev) => [created, ...prev]);
    }
    const baseMsg = payload.maskBase64
      ? `已送出局部塗抹重繪任務 (${created.id})`
      : `已送出全圖微調任務 (${created.id})`;
    setStatusMsg(payload.translationNotice ? `${baseMsg}｜${payload.translationNotice}` : baseMsg);
  };

  const confirmDeleteJob = async () => {
    if (!pendingDelete) return;
    const target = pendingDelete;
    const shouldDeleteDrive = deleteFromDrive;
    setPendingDelete(null);
    setDeleteFromDrive(false);
    setError(null);
    setStatusMsg(null);
    try {
      await deleteRenderJob(useCloud, target.id);
      if (!useCloud) {
        setJobs((prev) => prev.filter((j) => j.id !== target.id));
      }
      if (shouldDeleteDrive && target.outputDrivePath) {
        if (useCloud && gatewayConfig?.url && user) {
          await deleteDriveMediaFiles(gatewayConfig.url, user, [target.outputDrivePath]);
          setStatusMsg('已刪除紀錄並一併移除雲端硬碟上的圖片檔案');
        } else {
          setError('已刪除 App 紀錄，但 Colab 未連線，無法刪除雲端硬碟檔案');
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <section className="dj-tab-enter space-y-5">
      <ConfirmDialog
        open={Boolean(pendingDelete)}
        title="刪除算圖紀錄"
        message={`確定要刪除這筆紀錄「${pendingDelete?.prompt || pendingDelete?.id || ''}」嗎？`}
        checkboxLabel={
          pendingDelete?.outputDrivePath
            ? `一併刪除 Google 雲端硬碟上的圖片 (${pendingDelete.outputDrivePath})`
            : undefined
        }
        checkboxChecked={deleteFromDrive}
        onCheckboxChange={setDeleteFromDrive}
        onConfirm={confirmDeleteJob}
        onCancel={() => {
          setPendingDelete(null);
          setDeleteFromDrive(false);
        }}
      />

      <ImageEditModal
        open={Boolean(editingJob)}
        sourceJob={editingJob}
        presets={presets}
        defaultPresetId={selectedPreset?.id || ''}
        onClose={() => setEditingJob(null)}
        onSubmitEdit={handleEditSubmit}
      />

      <div className="flex items-center justify-between border-b border-white/14 pb-3">
        <div className="flex items-center gap-2.5">
          <span className="dj-tnum text-xs tracking-widest text-[#6E7371]">[ 03 ]</span>
          <h2 className="dj-serif text-base font-semibold tracking-wider text-[#F4F4F0]">
            單張生圖管線
          </h2>
        </div>
        <span className="dj-tnum text-[11px] tracking-widest px-2.5 py-1 border border-white/14 text-[#9A9E9C]">
          {gatewayConfig?.vramMode === 'high_vram' ? 'L4/A100' : 'T4/LOCAL'}
        </span>
      </div>

      {translationWarning && (
        <div className="dj-panel-reveal p-3.5 border border-[#B86B4B] bg-[#B86B4B]/15 text-xs text-[#F4F4F0] space-y-2">
          <div className="flex items-start justify-between gap-2">
            <span className="font-semibold text-[#F4F4F0] leading-relaxed">
              {translationWarning}
            </span>
            <button
              type="button"
              onClick={() => setTranslationWarning(null)}
              className="shrink-0 min-h-[32px] px-2 border border-white/20 text-[11px] text-[#9A9E9C] hover:text-[#F4F4F0]"
            >
              關閉
            </button>
          </div>
          <button
            type="button"
            onClick={() => setShowTranslatorConfig(true)}
            className="min-h-[40px] px-3 border border-[#B86B4B] bg-[#0E0F12] text-[11px] tracking-wider text-[#F4F4F0]"
          >
            開啟 OpenRouter 模型設定
          </button>
        </div>
      )}

      <div className="dj-surface-card border border-white/14">
        <button
          type="button"
          onClick={() => setShowTranslatorConfig((v) => !v)}
          className="w-full min-h-[48px] px-4 py-2.5 flex items-center justify-between text-left"
        >
          <div className="space-y-0.5">
            <div className="text-xs font-medium tracking-wider text-[#F4F4F0]">
              OpenRouter 翻譯引擎設定
            </div>
            <div className="dj-tnum text-[11px] text-[#9A9E9C] truncate max-w-[240px]">
              {openRouterKey.trim()
                ? `已設定金鑰 · ${openRouterModel || DEFAULT_OPENROUTER_MODEL}`
                : '未設定金鑰（目前使用 Gemini / 免費備援）'}
            </div>
          </div>
          <span className="dj-tnum text-[11px] tracking-widest text-[#9A9E9C]">
            {showTranslatorConfig ? '收合' : '展開'}
          </span>
        </button>

        {showTranslatorConfig && (
          <div className="px-4 pb-4 pt-2 border-t border-white/10 space-y-3">
            <label className="block space-y-1">
              <span className="text-[11px] text-[#9A9E9C] block">
                OpenRouter API Key（僅儲存於本機裝置）
              </span>
              <input
                type="password"
                value={openRouterKey}
                onChange={(e) => {
                  const val = e.target.value;
                  setOpenRouterKey(val);
                  saveOpenRouterApiKey(val);
                }}
                placeholder="sk-or-v1-..."
                autoComplete="off"
                className="w-full min-h-[48px] px-3 py-2 bg-[#0E0F12] border border-white/14 text-xs text-[#F4F4F0] placeholder-[#6E7371] focus:outline-none focus:border-white/45"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#9A9E9C] block">
                OpenRouter 模型 ID（預設免費無審查主力模型）
              </span>
              <input
                type="text"
                value={openRouterModel}
                onChange={(e) => {
                  const val = e.target.value;
                  setOpenRouterModel(val);
                  saveOpenRouterModel(val);
                }}
                placeholder={DEFAULT_OPENROUTER_MODEL}
                className="w-full min-h-[48px] px-3 py-2 bg-[#0E0F12] border border-white/14 dj-tnum text-xs text-[#F4F4F0] placeholder-[#6E7371] focus:outline-none focus:border-white/45"
              />
            </label>

            <div className="flex items-center justify-between gap-2 pt-1">
              <span className="text-[11px] text-[#6E7371] leading-relaxed">
                若遇到額度上限、模型下架或連續失敗，系統會跳出提醒，可回對話重新挑選免費模型。
              </span>
              <button
                type="button"
                onClick={() => {
                  setOpenRouterModel(DEFAULT_OPENROUTER_MODEL);
                  saveOpenRouterModel(DEFAULT_OPENROUTER_MODEL);
                }}
                className="shrink-0 min-h-[40px] px-3 border border-white/14 bg-[#0E0F12] text-[11px] text-[#9A9E9C] hover:text-[#F4F4F0]"
              >
                重設預設模型
              </button>
            </div>
          </div>
        )}
      </div>

      <form onSubmit={handleSubmit} className="dj-surface-card p-4 space-y-3.5">
        <div className="space-y-1.5">
          <span className="text-xs text-[#9A9E9C] block">圖片風格 (StylePreset)</span>
          <ArchSelect
            value={selectedPreset?.id || ''}
            onChange={setSelectedPresetId}
            placeholder="尚無圖片風格預設"
            options={presets.map((p) => ({
              value: p.id,
              label: `${p.name} (${p.sampler} / ${p.steps} steps)`,
            }))}
          />
        </div>

        <div className="space-y-1.5">
          <span className="text-xs text-[#9A9E9C] block">主力底模 (Checkpoint)</span>
          <ArchSelect
            value={checkpointOverride}
            onChange={setCheckpointOverride}
            options={[
              {
                value: '',
                label: `跟隨風格預設（${
                  selectedPreset?.checkpointName === FLUX_CHECKPOINT
                    ? 'FLUX.1-dev FP8'
                    : selectedPreset?.checkpointName === REALISTIC_CHECKPOINT
                      ? 'RealVisXL V5.0'
                      : 'Animagine XL 3.1'
                }）`,
              },
              { value: FLUX_CHECKPOINT, label: 'FLUX.1-dev FP8（寫實人像 / 風景天花板）' },
              { value: REALISTIC_CHECKPOINT, label: 'RealVisXL V5.0（SDXL 最強寫實 / 相容 LoRA）' },
              { value: ANIME_CHECKPOINT, label: 'Animagine XL 3.1（動漫 / 光影 / 插畫天花板）' },
            ]}
          />
        </div>

        <label className="block space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="text-xs text-[#9A9E9C]">畫面描述 (Prompt)</span>
            <span className="text-[10px] text-[#4C7C62]">支援中文自動轉英文</span>
          </div>
          <textarea
            rows={3}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="直接輸入中文即可，例如：一隻可愛的橘貓在蓬鬆白雲上睡覺"
            className="w-full p-3 bg-[#0E0F12] border border-white/14 text-sm text-[#F4F4F0] placeholder:text-[#6E7371] leading-relaxed focus:outline-none focus:border-white/40"
          />
        </label>

        {/* 照片比例與直橫方向選擇 */}
        <div className="space-y-2 pt-0.5">
          <div className="flex items-center justify-between">
            <span className="text-xs text-[#9A9E9C]">照片尺寸比例與方向</span>
            <span className="dj-tnum text-[11px] text-[#6E7371]">{activeResolution}</span>
          </div>

          <div className="grid grid-cols-4 gap-1.5">
            {ASPECT_RATIOS.map((r) => {
              const active = aspectRatio === r.id;
              return (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => setAspectRatio(r.id)}
                  className={`dj-tnum min-h-[48px] border text-xs font-medium transition-all active:scale-[0.96] ${
                    active
                      ? 'bg-[#F4F4F0] text-[#0E0F12] border-[#F4F4F0]'
                      : 'bg-[#0E0F12] text-[#9A9E9C] border-white/14 hover:border-white/30'
                  }`}
                >
                  {r.id}
                </button>
              );
            })}
          </div>

          <div className="grid grid-cols-2 gap-2">
            {[
              { id: 'portrait' as const, label: '直式 (Portrait)' },
              { id: 'landscape' as const, label: '橫式 (Landscape)' },
            ].map((o) => {
              const active = orientation === o.id;
              const disabled = aspectRatio === '1:1';
              return (
                <button
                  key={o.id}
                  type="button"
                  disabled={disabled}
                  onClick={() => setOrientation(o.id)}
                  className={`min-h-[48px] border text-xs font-medium tracking-wider transition-all active:scale-[0.96] disabled:opacity-40 ${
                    active && !disabled
                      ? 'bg-white/15 text-[#F4F4F0] border-white/45'
                      : 'bg-[#0E0F12] text-[#9A9E9C] border-white/14'
                  }`}
                >
                  {o.label}
                </button>
              );
            })}
          </div>
        </div>

        <ReferenceImagesPicker
          images={refImages}
          mode={refMode}
          weight={refWeight}
          onChangeImages={setRefImages}
          onChangeMode={setRefMode}
          onChangeWeight={setRefWeight}
        />

        {statusMsg && (
          <div className="dj-panel-reveal p-3 border border-[#4C7C62] bg-[#4C7C62]/10 text-xs text-[#4C7C62] break-words">
            {statusMsg}
          </div>
        )}

        {error && (
          <div className="dj-panel-reveal p-3 border border-[#B86B4B] bg-[#B86B4B]/10 text-xs text-[#F4F4F0] break-all">
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting || !selectedPreset}
          className="dj-btn dj-btn-primary w-full"
          data-testid="submit-render-btn"
        >
          {submitting ? '送出 RenderJob 中...' : '送出單張生圖 (RenderJob)'}
        </button>
      </form>

      {/* RenderJob 即時進度與縮圖預覽 */}
      <div className="space-y-3">
        <div className="flex items-center justify-between text-[11px] text-[#6E7371]">
          <span className="tracking-widest">RENDER JOBS</span>
          <span className="dj-tnum">{String(jobs.length).padStart(2, '0')}</span>
        </div>

        {jobs.length === 0 ? (
          <div className="dj-surface-card p-6 text-center space-y-1.5">
            <p className="text-sm text-[#9A9E9C]">尚無生圖任務紀錄</p>
            <p className="text-xs text-[#6E7371]">送出後將即時顯示進度與 WebP 縮圖預覽</p>
          </div>
        ) : (
          jobs.map((job) => (
            <div key={job.id} className="dj-surface-card p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <span className="dj-tnum text-[11px] text-[#6E7371] block truncate">
                    {job.id}
                  </span>
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-1">
                    {job.aspectRatio && (
                      <span className="dj-tnum text-[10px] text-[#9A9E9C]">
                        {job.aspectRatio} / {job.orientation === 'landscape' ? '橫式' : '直式'}
                      </span>
                    )}
                    {(job.stylePresetName ||
                      presets.find((p) => p.id === job.stylePresetId)?.name) && (
                      <span className="text-[10px] px-1.5 py-0.5 border border-white/14 text-[#F4F4F0]/80">
                        風格：{job.stylePresetName || presets.find((p) => p.id === job.stylePresetId)?.name}
                      </span>
                    )}
                    {(() => {
                      const rawCkpt =
                        job.checkpointName ||
                        presets.find((p) => p.id === job.stylePresetId)?.checkpointName ||
                        '';
                      if (!rawCkpt) return null;
                      const label =
                        rawCkpt === FLUX_CHECKPOINT
                          ? 'FLUX.1-dev FP8'
                          : rawCkpt === REALISTIC_CHECKPOINT
                            ? 'RealVisXL V5.0'
                            : rawCkpt === ANIME_CHECKPOINT
                              ? 'Animagine XL 3.1'
                              : rawCkpt.replace(/\.safetensors$/i, '');
                      return (
                        <span className="dj-tnum text-[10px] px-1.5 py-0.5 border border-[#4C7C62]/50 text-[#4C7C62]">
                          底模：{label}
                        </span>
                      );
                    })()}
                    {job.referenceCount && job.referenceCount > 0 ? (
                      <span className="dj-tnum text-[10px] px-1.5 py-0.5 border border-white/25 text-[#F4F4F0]/90">
                        {job.referenceMode === 'subject' ? '鎖主體' : '鎖人臉'} ×{job.referenceCount}
                      </span>
                    ) : null}
                  </div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span
                    className={`dj-tnum text-[10px] tracking-widest px-2 py-0.5 border ${
                      job.status === 'completed'
                        ? 'border-[#4C7C62] text-[#4C7C62]'
                        : job.status === 'failed'
                          ? 'border-[#B86B4B] text-[#B86B4B]'
                          : 'border-white/30 text-[#F4F4F0]'
                    }`}
                  >
                    {job.status.toUpperCase()} {job.progress}%
                  </span>
                  <button
                    type="button"
                    onClick={() => setPendingDelete(job)}
                    className="min-h-[48px] px-2.5 border border-[#B86B4B]/40 text-[11px] tracking-widest text-[#B86B4B] hover:border-[#B86B4B] active:scale-[0.96] transition-all"
                  >
                    刪除
                  </button>
                </div>
              </div>

              {job.prompt && (
                <p className="text-xs text-[#F4F4F0]/90 leading-relaxed">{job.prompt}</p>
              )}

              <div className="w-full h-[2px] bg-white/10 overflow-hidden">
                <div
                  className="h-full bg-[#F4F4F0] transition-all duration-300"
                  style={{ width: `${Math.min(100, Math.max(0, job.progress))}%` }}
                />
              </div>

              {job.thumbnailWebp && (
                <div className="dj-curtain-wrap border border-white/14">
                  <img
                    src={job.thumbnailWebp}
                    alt={job.prompt || 'Render result'}
                    className="w-full h-auto dj-curtain-media is-revealed"
                  />
                </div>
              )}

              {job.status === 'completed' && job.outputDrivePath && (
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="dj-tnum text-[11px] text-[#9A9E9C] truncate">
                    DRIVE / {job.outputDrivePath}
                  </span>
                  <button
                    type="button"
                    onClick={() => setEditingJob(job)}
                    className="min-h-[48px] px-3 border border-white/25 text-xs tracking-widest text-[#F4F4F0] hover:border-white/50 active:scale-[0.96] transition-all shrink-0"
                    data-testid={`edit-job-${job.id}`}
                  >
                    微調 / 重繪
                  </button>
                </div>
              )}

              {job.errorMessage && (
                <p className="text-xs text-[#B86B4B] break-all">{job.errorMessage}</p>
              )}
            </div>
          ))
        )}
      </div>
    </section>
  );
};
