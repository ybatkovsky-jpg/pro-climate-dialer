export const API = '/studio/api/v1';
export type Role = 'owner' | 'admin' | 'manager' | 'dictor';
export interface Me { id: string; login: string; expires_at: number }
export interface Organization { id: string; name: string; role: Role }
export interface Health { status: string; mode: string }
export class ApiError extends Error {
  constructor(public status: number, public code: string, public requestId?: string, public jobId?: string) {
    super(code); this.name = 'ApiError';
  }
}
function csrfCookie(): string | undefined {
  const part = document.cookie.split(';').map(x => x.trim()).find(x => x.startsWith('__Host-studio-csrf='));
  return part?.slice('__Host-studio-csrf='.length);
}
export async function api<T>(path: string, init: { method?: string; body?: unknown; signal?: AbortSignal; parseJson?: (raw:string)=>unknown } = {}): Promise<T> {
  if (!path.startsWith('/') || path.startsWith('//')) throw new Error('Invalid API path');
  const method = init.method ?? 'GET';
  const headers = new Headers({ Accept: 'application/json' });
  if (init.body !== undefined) headers.set('Content-Type', 'application/json');
  if (method !== 'GET' && path !== '/auth/login') {
    const csrf = csrfCookie();
    if (csrf) headers.set('X-CSRF-Token', csrf);
  }
  let response: Response;
  try {
    response = await fetch(API + path, { method, headers, credentials: 'same-origin',
      cache: 'no-store', redirect: 'error', body: init.body === undefined ? undefined : JSON.stringify(init.body), signal: init.signal });
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e;
    throw new ApiError(0, 'network');
  }
  let value: unknown;
  try { value = response.ok&&init.parseJson ? init.parseJson(await response.text()) : await response.json(); } catch { throw new ApiError(response.status, 'invalid_response'); }
  if (!response.ok) {
    const problem = value as { code?: string; request_id?: string; job_id?: string } | null;
    throw new ApiError(response.status, problem?.code ?? 'request_failed', problem?.request_id, problem?.job_id);
  }
  return value as T;
}
export function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Не удалось выполнить операцию.';
  if (error.code === 'missing_clip') return 'Аудиофайл отсутствует (missing_clip). Подготовка заблокирована.';
  if (error.code === 'changed_clip') return 'Нарушена целостность аудиофайла (changed_clip). Подготовка заблокирована.';
  if (error.code === 'decoder_unavailable') return 'Декодер недоступен. Обратитесь к администратору.';
  if (error.code === 'audio_invalid') return 'Файл не соответствует допустимому формату WAV PCM16 или WebM/Opus либо длительности до 60 секунд.';
  if (error.code === 'audio_too_large') return 'Файл превышает лимит 20 МиБ.';
  if (error.code === 'audio_quota') return 'Лимит приватного хранилища исчерпан. Обратитесь к администратору.';
  if (error.code === 'audio_timeout') return 'Истекло время передачи записи. Повторите сохранение той же записи.';
  if (error.code === 'consent_required') return 'Нет действующего согласия назначенного диктора.';
  if (error.code === 'knowledge_invalid') return 'Карточка или набор знаний не соответствует требованиям проверки.';
  if (error.code === 'knowledge_not_approved') return 'Знание не утверждено. Выберите утверждённую версию.';
  if (error.code === 'knowledge_superseded') return 'Версия знания устарела. Обновите список утверждённых версий.';
  if (error.code === 'generation_invalid') return 'Провайдер вернул неполное или недопустимое предложение. Черновик не изменён.';
  if (error.code === 'generation_timeout') return 'Истекло время ожидания. Проверьте историю заданий перед повтором.';
  if (error.code === 'generation_provider_failed') return 'Провайдер недоступен. Черновик не изменён.';
  if (error.code === 'invalid_credentials') return 'Неверный логин или пароль.';
  if (error.code === 'csrf_failed') return 'Проверка безопасности не пройдена. Обновите страницу.';
  return ({0:'Нет связи с сервером. Проверьте подключение и повторите.',401:'Сеанс завершён. Войдите снова.',403:'Недостаточно прав для этого действия.',404:'Объект не найден или недоступен.',409:'Данные изменились. Обновите страницу и повторите.',422:'Проверьте введённые данные.',429:'Слишком много запросов. Повторите позже.',503:'Хранилище временно недоступно.'} as Record<number,string>)[error.status] ?? 'Не удалось выполнить операцию.';
}
