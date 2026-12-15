import { ApiError, errorText } from './api';
export function Problem({error}:{error:unknown}) {
  if (!error) return null;
  return <div className="notice error" role="alert">{errorText(error)}{error instanceof ApiError && error.requestId && <small>Код обращения: {error.requestId}</small>}</div>;
}
