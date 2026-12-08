/**
 * Browser-visible configuration. Values prefixed NEXT_PUBLIC_ are inlined at
 * build time, so this file must never reference secrets.
 */
export const API_BASE_URL = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/+$/, "");
