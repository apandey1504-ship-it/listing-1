"""
FastAPI backend for the bulk listing tool.

Endpoints:
  POST /process   - accepts a batch of products (JSON) + image files (multipart),
                     runs the full pipeline, returns approved items + review queue
  GET  /export/{job_id}/{channel} - downloads the generated CSV for that channel

Run locally:
  pip install -r requirements.txt
  uvicorn main:app --reload --port 8000

Deploy: see README.md in the project root — this backend needs a real host
(Render/Railway/Fly.io), NOT Vercel serverless, because background removal
downloads a ~176MB model on first run and needs a persistent, longer-running
process than serverless functions are built for.
"""

import os
import shutil
import uuid
import json

from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from orchestrator import VendorInput, process_batch

app = FastAPI(title="Bulk Listing Tool API")

# Allow the Vercel-hosted frontend to call this API. Restrict origins to your
# real frontend domain before going live — "*" is fine for local testing only.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

JOBS_DIR = "jobs"
os.makedirs(JOBS_DIR, exist_ok=True)


@app.post("/process")
async def process(
    products_json: str = Form(...),   # JSON string: list of product dicts (see README for schema)
    images: list[UploadFile] = File(...),
    channels: str = Form("amazon,shopify"),
):
    job_id = str(uuid.uuid4())[:8]
    work_dir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(work_dir, exist_ok=True)

    products = json.loads(products_json)

    # save uploaded images, matched to products by filename
    image_paths = {}
    for img in images:
        dest = os.path.join(work_dir, img.filename)
        with open(dest, "wb") as f:
            shutil.copyfileobj(img.file, f)
        image_paths[img.filename] = dest

    items = []
    for p in products:
        items.append(VendorInput(
            row_id=p["row_id"],
            title=p["title"],
            price=p["price"],
            quantity=p.get("quantity", 1),
            brand=p.get("brand", ""),
            image_path=image_paths[p["image_filename"]],
            category=p.get("category", "general"),
            components=p.get("components", []),
            parent_sku=p.get("parent_sku"),
            variant_attribute=p.get("variant_attribute"),
            variant_value=p.get("variant_value"),
            keywords=p.get("keywords", []),
            category_fields=p.get("category_fields", {}),
        ))

    result = process_batch(items, work_dir=work_dir, channels=channels.split(","))

    return JSONResponse({
        "job_id": job_id,
        "approved_skus": [p.canonical.sku for p in result["approved"]],
        "review_queue": result["review_queue"],
        "export_channels": list(result["exports"].keys()),
    })


@app.get("/export/{job_id}/{channel}")
async def download_export(job_id: str, channel: str):
    path = os.path.join(JOBS_DIR, job_id, f"export_{channel}.csv")
    if not os.path.exists(path):
        return JSONResponse({"error": "export not found"}, status_code=404)
    return FileResponse(path, filename=f"{channel}_listings.csv")


@app.get("/health")
async def health():
    return {"status": "ok"}
