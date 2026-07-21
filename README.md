# Bulk listing tool — prototype

Two parts:
- `backend/` — Python/FastAPI service that does the real work: image quality
  checks, background removal, metadata stripping, listing classification
  (single/variant/bundle), SEO copy generation, and marketplace CSV export.
- `frontend/` — Next.js app (upload form + results view), meant for Vercel.

## Why two separate deployments, not one

Background removal downloads and runs a ~176MB ML model. That needs a real,
persistent server — not Vercel's serverless functions, which have execution
time and package-size limits built for short-lived requests. So: **frontend
on Vercel, backend on a host built for long-running Python processes.**

## Step 1 — get this code onto GitHub

```bash
cd synckart-tool
git init
git add .
git commit -m "initial prototype"
```
Create a new empty repo on https://github.com/new, then:
```bash
git remote add origin https://github.com/<your-username>/<repo-name>.git
git branch -M main
git push -u origin main
```
(If you have Claude Code installed, it can do this whole step for you —
just ask it to push this project to a new GitHub repo.)

## Step 2 — deploy the backend

Recommended: **Render** (has a free tier, supports Docker, handles the model
download fine). Railway or Fly.io work the same way.

On Render:
1. New → Web Service → connect your GitHub repo
2. Root directory: `backend`
3. Environment: Docker (it will use the included `Dockerfile` automatically)
4. Deploy — first build takes a few extra minutes since it downloads the
   background-removal model during the build step
5. Once live, copy the service URL (e.g. `https://synckart-backend.onrender.com`)
6. Visit `<that-url>/health` — you should see `{"status":"ok"}`

## Step 3 — deploy the frontend to Vercel

1. Go to https://vercel.com/new, import the same GitHub repo
2. Set **root directory** to `frontend` in the import settings
3. Add an environment variable:
   - `NEXT_PUBLIC_API_URL` = the Render backend URL from Step 2
4. Deploy. Vercel gives you a live URL immediately, and redeploys
   automatically on every future `git push`.

## Step 4 — test it

Open the Vercel URL, keep the sample JSON in the textbox as-is, upload any
JPEG named `shampoo200.jpg` (matching the sample's `image_filename`), and
click "run pipeline." You should see either an approved SKU with a
downloadable CSV, or a review-queue entry explaining exactly why the photo
didn't pass (usually a blur or resolution flag on a low-quality test photo).

## Local testing (before deploying anything)

Backend:
```bash
cd backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```
Frontend (in a separate terminal):
```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```
Open http://localhost:3000

## What's genuinely production-ready vs. what still needs work

**Solid and tested** (see the earlier conversation for real test runs):
image quality scoring, EXIF stripping, background removal, single/variant/
bundle classification, SEO copy generation with pharmacy/grocery compliance
checks, Amazon/Shopify/Etsy CSV field mapping.

**Needs work before this is a real product:**
- **Image storage**: currently images are saved to local disk on the backend
  server. Swap this for S3/Cloudinary/similar before real traffic — local
  disk won't survive redeploys or scale past one server.
- **Auth & multi-tenancy**: there's no login system or per-vendor data
  isolation yet — needed before this becomes a real multi-vendor SaaS.
- **Etsy variant handling**: the adapter currently treats Etsy listings as
  one row each; real multi-variant Etsy listings need its separate
  variations/inventory CSV structure, intentionally not guessed at here.
- **AI-origin detection**: heuristic only (see `pipeline.py` comments) —
  needs real-world tuning and should always stay a review flag, never an
  auto-reject.
- **Barcode/manufacturer image lookup**: discussed as a legitimate image
  source for packaged grocery/pharmacy goods, but not yet wired to any
  barcode-database API — currently the system only accepts vendor-uploaded
  photos.
- **Category-specific Amazon templates**: Amazon's real bulk-upload
  templates vary by category and change over time — verify the exact
  column set against Amazon's current template for your categories before
  a real upload.
