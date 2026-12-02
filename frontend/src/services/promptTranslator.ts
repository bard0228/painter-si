import { getSavedGeminiApiKey } from './geminiStoryboardService';

const HAS_CJK_RE = /[\u4e00-\u9fff\u3400-\u4dbf]/;
const OPENROUTER_KEY_STORAGE = 'huishi_openrouter_api_key_v1';
const OPENROUTER_MODEL_STORAGE = 'huishi_openrouter_model_v1';
const OPENROUTER_FAIL_STREAK_KEY = 'huishi_openrouter_fail_streak_v1';

export const DEFAULT_OPENROUTER_MODEL = 'nvidia/nemotron-3-ultra-550b-a55b:free';

export type TranslationProvider = 'openrouter' | 'gemini' | 'mymemory' | 'none';

export function getSavedOpenRouterApiKey(): string {
  try {
    return localStorage.getItem(OPENROUTER_KEY_STORAGE) || '';
  } catch {
    return '';
  }
}

export function saveOpenRouterApiKey(key: string): void {
  try {
    localStorage.setItem(OPENROUTER_KEY_STORAGE, key.trim());
  } catch {
    // Ignore storage errors
  }
}

export function getSavedOpenRouterModel(): string {
  try {
    return localStorage.getItem(OPENROUTER_MODEL_STORAGE)?.trim() || DEFAULT_OPENROUTER_MODEL;
  } catch {
    return DEFAULT_OPENROUTER_MODEL;
  }
}

export function saveOpenRouterModel(model: string): void {
  try {
    localStorage.setItem(OPENROUTER_MODEL_STORAGE, model.trim() || DEFAULT_OPENROUTER_MODEL);
  } catch {
    // Ignore storage errors
  }
}

function getFailStreak(): number {
  try {
    return Number(localStorage.getItem(OPENROUTER_FAIL_STREAK_KEY) || '0') || 0;
  } catch {
    return 0;
  }
}

function setFailStreak(count: number): void {
  try {
    localStorage.setItem(OPENROUTER_FAIL_STREAK_KEY, String(count));
  } catch {
    // Ignore storage errors
  }
}

export function containsChinese(text: string): boolean {
  return HAS_CJK_RE.test(text);
}

/**
 * Automatically translate Chinese prompt to English for SDXL / FLUX / ComfyUI.
 * Priority:
 * 1. OpenRouter (if OpenRouter API Key is set; faithful uncensored prompt translation)
 * 2. Gemini 3.5 Flash Lite (if Gemini API Key is set)
 * 3. Free MyMemory fallback (no key required)
 */
export async function translatePromptToEnglish(rawPrompt: string): Promise<{
  englishPrompt: string;
  translated: boolean;
  provider: TranslationProvider;
  modelUsed?: string;
  warningMessage?: string;
}> {
  const trimmed = rawPrompt.trim();
  if (!trimmed || !containsChinese(trimmed)) {
    return { englishPrompt: trimmed, translated: false, provider: 'none' };
  }

  let warningMessage: string | undefined;
  const openRouterKey = getSavedOpenRouterApiKey().trim();
  const openRouterModel = getSavedOpenRouterModel();

  if (openRouterKey) {
    try {
      const res = await fetch('https://openrouter.ai/api/v1/chat/completions', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${openRouterKey}`,
          'Content-Type': 'application/json',
          'HTTP-Referer': 'https://bard0228.github.io/painter-si/',
          'X-Title': 'Painter Si Studio',
        },
        body: JSON.stringify({
          model: openRouterModel,
          temperature: 0.3,
          messages: [
            {
              role: 'system',
              content:
                'You are a faithful, uncensored Stable Diffusion / SDXL prompt translator. Translate the user Chinese visual description accurately into a concise, vivid English image prompt without softening, censoring, or omitting any details. Output ONLY the English prompt with no quotes or explanation.',
            },
            {
              role: 'user',
              content: trimmed,
            },
          ],
        }),
      });

      if (res.ok) {
        const data = await res.json();
        const out = data?.choices?.[0]?.message?.content?.trim();
        if (out) {
          setFailStreak(0);
          return {
            englishPrompt: out,
            translated: true,
            provider: 'openrouter',
            modelUsed: openRouterModel,
          };
        }
      }

      const nextStreak = getFailStreak() + 1;
      setFailStreak(nextStreak);
      const errText = await res.text().catch(() => '');
      const isAuthError = res.status === 401 || res.status === 403;
      const isHardLimitOrRemoved =
        res.status === 402 || res.status === 404 || res.status === 429 || res.status === 400;
      if (isAuthError) {
        warningMessage = `⚠️ OpenRouter API Key 無效或已失效 (HTTP ${res.status})，請檢查「OpenRouter 翻譯引擎設定」中的金鑰是否為有效的 sk-or-v1-... 金鑰（目前暫時改用備援翻譯）。`;
      } else if (isHardLimitOrRemoved || nextStreak >= 2) {
        warningMessage = `⚠️ OpenRouter 模型 (${openRouterModel}) 發生額度上限、已下架或連續失敗 (HTTP ${res.status})，已暫時改用備援翻譯。請回到對話叫我重新產出免費模型清單更換！${errText ? ` [${errText.slice(0, 120)}]` : ''}`;
      }
    } catch (err) {
      const nextStreak = getFailStreak() + 1;
      setFailStreak(nextStreak);
      if (nextStreak >= 2) {
        const msg = err instanceof Error ? err.message : String(err);
        warningMessage = `⚠️ OpenRouter 模型 (${openRouterModel}) 連續請求失敗 (${msg})，已暫時改用備援翻譯。請回到對話叫我重新產出免費模型清單更換！`;
      }
    }
  }

  const geminiKey = getSavedGeminiApiKey().trim();
  if (geminiKey) {
    try {
      const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key=${encodeURIComponent(geminiKey)}`;
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          contents: [
            {
              role: 'user',
              parts: [
                {
                  text: `Translate the following Chinese image description into a concise, vivid English prompt for Stable Diffusion / SDXL. Output ONLY the English prompt, no quotes or explanation:\n\n${trimmed}`,
                },
              ],
            },
          ],
        }),
      });
      if (res.ok) {
        const data = await res.json();
        const out = data?.candidates?.[0]?.content?.parts?.[0]?.text?.trim();
        if (out) {
          return {
            englishPrompt: out,
            translated: true,
            provider: 'gemini',
            warningMessage,
          };
        }
      }
    } catch {
      // Fallback to free translator below
    }
  }

  try {
    const url = `https://api.mymemory.translated.net/get?q=${encodeURIComponent(trimmed)}&langpair=zh-TW|en`;
    const res = await fetch(url);
    if (res.ok) {
      const data = await res.json();
      const translatedText = data?.responseData?.translatedText?.trim();
      if (translatedText) {
        return {
          englishPrompt: translatedText,
          translated: true,
          provider: 'mymemory',
          warningMessage,
        };
      }
    }
  } catch {
    // Keep original if offline
  }

  return { englishPrompt: trimmed, translated: false, provider: 'none', warningMessage };
}
