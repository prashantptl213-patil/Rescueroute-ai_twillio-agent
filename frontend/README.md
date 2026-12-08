# RescueRoute AI — dashboard

Next.js (App Router, TypeScript, Tailwind CSS). See the repository root README and `docs/setup.md`.

```bash
npm install
npm run dev        # http://localhost:3000
npm run lint
npm run build
```

`NEXT_PUBLIC_API_BASE_URL` (default `http://localhost:8000`) is inlined at build time. Never put secrets in `NEXT_PUBLIC_` variables.
