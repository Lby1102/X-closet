import { useEffect, useRef } from 'react';

export function useAbortController() {
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  function next() {
    controller.current?.abort();
    controller.current = new AbortController();
    return controller.current;
  }
  return { next, current: controller };
}
