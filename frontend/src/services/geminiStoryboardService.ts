import { nowTaipeiIso } from '../data/defaultStylePresets';
import type { Shot, Storyboard } from '../types/domain';

const GEMINI_KEY_STORAGE = 'huishi_gemini_api_key_v1';

export function getSavedGeminiApiKey(): string {
  try {
    return localStorage.getItem(GEMINI_KEY_STORAGE) || import.meta.env.VITE_GEMINI_API_KEY || '';
  } catch {
    return import.meta.env.VITE_GEMINI_API_KEY || '';
  }
}

export function saveGeminiApiKey(key: string): void {
  try {
    localStorage.setItem(GEMINI_KEY_STORAGE, key.trim());
  } catch {
    // Ignore storage quota errors
  }
}

interface GeminiStoryboardResponse {
  title: string;
  shots: Array<{
    visualDescription: string;
    subtitleText: string;
  }>;
}

export async function generateStoryboardWithGemini(params: {
  apiKey: string;
  synopsis: string;
  shotCount: number;
  globalStylePresetId?: string;
}): Promise<Storyboard> {
  const { apiKey, synopsis, shotCount, globalStylePresetId } = params;
  const cleanKey = apiKey.trim();
  if (!cleanKey) {
    throw new Error('請先填入 Gemini API Key');
  }
  if (!synopsis.trim()) {
    throw new Error('請先輸入故事大綱');
  }

  const models = ['gemini-3.5-flash-lite', 'gemini-2.5-flash'];

  const systemPrompt = [
    '你是一位專業電影分鏡導演與 AI 影像提示詞設計師。',
    `請將使用者提供的故事大綱，拆解為恰好 ${shotCount} 個「高度連貫、同一個世界觀」的連續鏡頭 (Shot)。`,
    '【極度重要 — 連貫性鐵律】：',
    '1. 先在心中鎖定唯一的主角外觀（品種/年齡/體型比例/服裝特徵）、唯一的固定場景（例如同一間暖黃燈籠木質日式拉麵店與木桌）、以及唯一的統一畫風與光線。',
    '2. 每一鏡的 visualDescription 都「必須明確重複」相同的主角外觀、體型比例與相同的背景環境，只改變鏡頭距離、動作進展與表情變化。',
    '3. 嚴禁在不同鏡頭混用不同畫風（例如不可在第 1 鏡寫 photorealistic、第 3 鏡卻寫 Pixar style），所有鏡頭畫風必須 100% 一致。',
    '4. 每個鏡頭的 visualDescription 請使用具體、適合 AI 生圖與圖生影（包含明確動態動作，如揮動、噴濺、翻倒）的英文描述。',
    '5. 每個鏡頭的 subtitleText 請使用簡潔自然的繁體中文字幕（每鏡約 6~18 字）。',
  ].join('\n');

  const body = {
    contents: [
      {
        role: 'user',
        parts: [{ text: `${systemPrompt}\n\n故事大綱：\n${synopsis.trim()}` }],
      },
    ],
    generationConfig: {
      responseMimeType: 'application/json',
      responseSchema: {
        type: 'OBJECT',
        properties: {
          title: { type: 'STRING' },
          shots: {
            type: 'ARRAY',
            items: {
              type: 'OBJECT',
              properties: {
                visualDescription: { type: 'STRING' },
                subtitleText: { type: 'STRING' },
              },
              required: ['visualDescription', 'subtitleText'],
            },
          },
        },
        required: ['title', 'shots'],
      },
    },
  };

  let res: Response | null = null;
  for (const model of models) {
    const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(cleanKey)}`;
    const attempt = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    res = attempt;
    if (attempt.ok || attempt.status !== 404) {
      break;
    }
  }

  if (!res || !res.ok) {
    const errText = res ? await res.text().catch(() => '') : '';
    throw new Error(`Gemini API 錯誤 (${res?.status ?? 500}): ${errText || res?.statusText || '未知錯誤'}`);
  }

  const json = await res.json();
  const rawText: string | undefined = json?.candidates?.[0]?.content?.parts?.[0]?.text;
  if (!rawText) {
    throw new Error('Gemini API 未回傳有效分鏡內容');
  }

  const parsed = JSON.parse(rawText) as GeminiStoryboardResponse;
  const ts = nowTaipeiIso();
  const sbId = `sb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;

  const shots: Shot[] = (parsed.shots || []).map((s, idx) => ({
    id: `shot-${idx + 1}-${Math.random().toString(36).slice(2, 6)}`,
    order: idx + 1,
    visualDescription: s.visualDescription || '',
    subtitleText: s.subtitleText || '',
    imageStylePresetId: globalStylePresetId || undefined,
    trimStartSec: 0,
    trimEndSec: 4,
    status: 'pending',
  }));

  return {
    id: sbId,
    title: (parsed.title || '未命名分鏡劇本').trim(),
    synopsis: synopsis.trim(),
    globalStylePresetId: globalStylePresetId || undefined,
    shots,
    createdAt: ts,
    updatedAt: ts,
  };
}
