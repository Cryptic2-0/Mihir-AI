"""Monthly running cost of the fraud-detection API on AWS.

Every AWS rate below was read out of AWS's own price list for ap-south-1
(Mumbai) -- the region the visit images already live in, so keeping the service
there avoids cross-region transfer entirely. Rates are stated per unit and the
arithmetic is done here rather than quoted from a calculator, so changing a
volume assumption re-costs the whole thing.

Usage:
    python scripts/cost_model.py
    python scripts/cost_model.py --images-per-month 60000 --checks-per-month 60000
    python scripts/cost_model.py --vector-store s3vectors --instance t4g.small
"""
import argparse
from dataclasses import dataclass

HOURS_PER_MONTH = 730.0

# --- AWS ap-south-1 (Mumbai) on-demand rates, USD ---------------------------
# Source: AWS Price List API, offer AmazonEC2 / AWSELB / AmazonS3 /
# AWSDataTransfer, region ap-south-1, retrieved 2026-08-03.
EC2_HOURLY = {
    "t4g.small": 0.0112,    # 2 vCPU, 2 GiB, Graviton
    "t4g.medium": 0.0224,   # 2 vCPU, 4 GiB, Graviton
    "t3.medium": 0.0448,    # 2 vCPU, 4 GiB, x86
    "c7g.large": 0.0491,    # 2 vCPU, 4 GiB, Graviton compute
    "t3.large": 0.0896,     # 2 vCPU, 8 GiB, x86
}
EBS_GP3_GB_MONTH = 0.0912
ALB_HOURLY = 0.0239
ALB_LCU_HOURLY = 0.008
S3_STANDARD_GB_MONTH = 0.025
S3_PUT_PER_REQUEST = 0.000005      # $0.005 per 1,000
S3_GET_PER_REQUEST = 0.0000004     # $0.004 per 10,000
S3_VECTORS_GB_MONTH = 0.066
DATA_OUT_GB = 0.1093               # first 10 TB/month

# --- external services ------------------------------------------------------
# Gemini embedding, standard tier. 258 tokens per image, measured against
# gemini-embedding-2 with countTokens on this dataset's selfies -- the count is
# flat regardless of file size, because the image is resized to a fixed grid.
GEMINI_PER_1M_TOKENS = 0.15
GEMINI_BATCH_PER_1M_TOKENS = 0.075
TOKENS_PER_IMAGE = 258

# Pinecone serverless, Standard plan. Priced as an alternative only: the
# service does not use Pinecone, it stores vectors in `image_vectors`.
PINECONE_MIN_MONTHLY = 50.0
PINECONE_STORAGE_GB_MONTH = 0.33
PINECONE_READ_PER_1M = 8.25
PINECONE_WRITE_PER_1M = 2.0

EMBEDDING_DIMS = 1536       # MRL prefix of the model's native 3072; see app/config.py
BYTES_PER_FLOAT = 4
METADATA_BYTES = 400          # post_user, dealer, timestamps, coordinates, urls
STAGES_PER_CHECK = 4          # the fraud check issues one query per stage


@dataclass
class Line:
    name: str
    detail: str
    monthly: float


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--images-per-month", type=int, default=60_000,
                   help="New selfies submitted per month")
    p.add_argument("--checks-per-month", type=int, default=0,
                   help="Fraud checks per month (defaults to one per image)")
    p.add_argument("--corpus", type=int, default=720_000,
                   help="Vectors held in the index after a year at this rate")
    p.add_argument("--avg-image-kb", type=float, default=28.0,
                   help="Average selfie size; the sample averages 28 KB")
    p.add_argument("--instance", default="t4g.medium", choices=sorted(EC2_HOURLY))
    p.add_argument("--instances", type=int, default=1, help="How many app instances")
    p.add_argument("--ebs-gb", type=float, default=30.0, help="Root volume per instance")
    p.add_argument("--alb", action="store_true", default=True, help="Front the service with an ALB")
    p.add_argument("--no-alb", dest="alb", action="store_false")
    p.add_argument("--alb-lcu", type=float, default=1.0, help="Average LCUs consumed")
    p.add_argument("--vector-store", default="self-hosted", choices=("pinecone", "s3vectors", "self-hosted"),
                   help="self-hosted = what the service actually runs (the vectors are a table in the "
                        "record database); pinecone and s3vectors price the managed alternatives")
    p.add_argument("--gemini-batch", action="store_true",
                   help="Price embeddings at the 50%% batch-API rate")
    p.add_argument("--store-images", action="store_true", default=True,
                   help="Keep a copy of each selfie in S3")
    p.add_argument("--no-store-images", dest="store_images", action="store_false")
    p.add_argument("--egress-gb", type=float, default=20.0,
                   help="Data served out per month (dashboard thumbnails, API responses)")
    return p.parse_args()


def build(args):
    checks = args.checks_per_month or args.images_per_month
    lines = []

    # --- compute ------------------------------------------------------------
    hourly = EC2_HOURLY[args.instance]
    compute = hourly * HOURS_PER_MONTH * args.instances
    lines.append(Line(
        "EC2", f"{args.instances} x {args.instance} @ ${hourly}/hr on demand", compute))

    ebs = args.ebs_gb * EBS_GP3_GB_MONTH * args.instances
    lines.append(Line("EBS gp3", f"{args.ebs_gb:.0f} GB x {args.instances} @ ${EBS_GP3_GB_MONTH}/GB-mo", ebs))

    if args.alb:
        alb = ALB_HOURLY * HOURS_PER_MONTH + ALB_LCU_HOURLY * args.alb_lcu * HOURS_PER_MONTH
        lines.append(Line("ALB", f"${ALB_HOURLY}/hr + {args.alb_lcu:.1f} LCU @ ${ALB_LCU_HOURLY}/LCU-hr", alb))

    # --- image storage ------------------------------------------------------
    if args.store_images:
        # A year of submissions is what actually sits in the bucket; the corpus
        # size is the honest number to charge storage against, not one month's.
        stored_gb = args.corpus * args.avg_image_kb / 1_048_576.0
        s3_storage = stored_gb * S3_STANDARD_GB_MONTH
        s3_requests = args.images_per_month * S3_PUT_PER_REQUEST + checks * 5 * S3_GET_PER_REQUEST
        lines.append(Line("S3 (selfies)",
                          f"{stored_gb:,.0f} GB @ ${S3_STANDARD_GB_MONTH}/GB-mo + requests",
                          s3_storage + s3_requests))

    egress = args.egress_gb * DATA_OUT_GB
    lines.append(Line("Data transfer out", f"{args.egress_gb:.0f} GB @ ${DATA_OUT_GB}/GB", egress))

    # --- embeddings ---------------------------------------------------------
    rate = GEMINI_BATCH_PER_1M_TOKENS if args.gemini_batch else GEMINI_PER_1M_TOKENS
    # One embedding per submitted image serves all four stages: the query
    # vector is computed once and only the metadata filter changes.
    tokens = checks * TOKENS_PER_IMAGE
    gemini = tokens / 1_000_000.0 * rate
    lines.append(Line("Gemini embeddings",
                      f"{checks:,} images x {TOKENS_PER_IMAGE} tokens @ ${rate}/1M"
                      + (" (batch)" if args.gemini_batch else ""),
                      gemini))

    # --- vector store -------------------------------------------------------
    vector_bytes = EMBEDDING_DIMS * BYTES_PER_FLOAT + METADATA_BYTES
    corpus_gb = args.corpus * vector_bytes / 1_073_741_824.0

    if args.vector_store == "pinecone":
        storage = corpus_gb * PINECONE_STORAGE_GB_MONTH
        # A read unit covers a slice of the scanned namespace; four filtered
        # queries per check is the shape this API actually issues.
        reads = checks * STAGES_PER_CHECK * 2 / 1_000_000.0 * PINECONE_READ_PER_1M
        writes = args.images_per_month * 4 / 1_000_000.0 * PINECONE_WRITE_PER_1M
        metered = storage + reads + writes
        billed = max(metered, PINECONE_MIN_MONTHLY)
        detail = (f"{corpus_gb:.1f} GB + {checks * STAGES_PER_CHECK:,} queries; "
                  f"metered ${metered:,.2f}, floored to the ${PINECONE_MIN_MONTHLY:.0f} plan minimum"
                  if billed > metered else f"{corpus_gb:.1f} GB + {checks * STAGES_PER_CHECK:,} queries")
        lines.append(Line("Pinecone (Standard)", detail, billed))
    elif args.vector_store == "s3vectors":
        lines.append(Line("S3 Vectors", f"{corpus_gb:.1f} GB @ ${S3_VECTORS_GB_MONTH}/GB-mo (+ request charges)",
                          corpus_gb * S3_VECTORS_GB_MONTH))
    else:
        lines.append(Line("pgvector", f"{corpus_gb:.1f} GB on the app instance's EBS, no separate service",
                          corpus_gb * EBS_GP3_GB_MONTH))

    return lines, checks, corpus_gb


def render(lines, args, checks, corpus_gb):
    total = sum(line.monthly for line in lines)
    aws_only = sum(line.monthly for line in lines
                   if line.name not in ("Gemini embeddings", "Pinecone (Standard)"))

    print(f"Fraud detection API -- monthly cost, ap-south-1 (Mumbai)")
    print(f"  {args.images_per_month:,} new images/month, {checks:,} checks/month, "
          f"{args.corpus:,}-vector corpus ({corpus_gb:.1f} GB of vectors)\n")

    width = max(len(l.name) for l in lines) + 2
    for line in lines:
        print(f"  {line.name:<{width}} ${line.monthly:>9,.2f}   {line.detail}")
    print(f"  {'':<{width}} {'-' * 11}")
    print(f"  {'TOTAL':<{width}} ${total:>9,.2f} / month   (~INR {total * 88:,.0f} at 88/USD)")
    print(f"  {'AWS only':<{width}} ${aws_only:>9,.2f} / month")
    print(f"\n  per check: ${total / max(checks, 1):.5f}   per 1,000 checks: ${total / max(checks, 1) * 1000:.2f}")
    return total


def main():
    args = parse_args()
    lines, checks, corpus_gb = build(args)
    render(lines, args, checks, corpus_gb)


if __name__ == "__main__":
    main()
