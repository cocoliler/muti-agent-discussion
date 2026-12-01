import { useRef } from 'react';
import { api, ApiError } from './discussions';

// 网络超时可能发生在服务端提交之后，重试同一份配置时复用原幂等键。
export function useCatalogWrite() {
  const previous = useRef<{ signature: string; key: string } | null>(null);
  return async function save<T>(path: string, body: object, method?: 'PUT') {
    const signature = JSON.stringify([method ?? 'POST', path, body]);
    const key = previous.current?.signature === signature ? previous.current.key : crypto.randomUUID();
    previous.current = { signature, key };
    try {
      const result = await api<T>(path, body, key, undefined, method);
      previous.current = null;
      return result;
    } catch (err) {
      if (err instanceof ApiError && err.status < 500) previous.current = null;
      throw err;
    }
  };
}
