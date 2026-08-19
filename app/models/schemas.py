"""Pydantic models for request/response validation."""
from typing import List, Optional, Dict, Any

from pydantic import BaseModel, Field


# --- Cost accounting ---------------------------------------------------------


class UsageReport(BaseModel):
    """Tokens and dollars for one image, or for a whole batch.

    `estimated` is true whenever any part came from a count rather than a
    billed figure: `embedContent` reports no usage, so the embedding tokens
    are always counted here, never measured.
    """

    vision_input_tokens: int = 0
    vision_output_tokens: int = 0
    vision_thought_tokens: int = Field(
        default=0, description="Billed at the output rate; separated so it can be seen"
    )
    image_embed_tokens: int = 0
    scene_embed_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    estimated: bool = True


# --- API 1: ingestion -------------------------------------------------------


class SceneReport(BaseModel):
    """What the vision probe read off the image while it was being embedded.

    Never fatal: `status` is "error" when the probe failed, and the image is
    still embedded, stored and indexed.
    """

    status: str = Field(..., description="success, disabled or error")
    people_count: Optional[int] = Field(default=None, description="People visible in the image")
    scene: Optional[str] = Field(default=None, description="Primary scene, e.g. Building Construction")
    construction_state: Optional[str] = Field(
        default=None, description="Stage of work, e.g. Excavation"
    )
    summary: Optional[str] = Field(default=None, description="One or two sentences on what is happening")
    equipment: List[str] = Field(default_factory=list, description="Major visible equipment")
    materials: List[str] = Field(default_factory=list, description="Major visible materials")
    activity_level: Optional[str] = Field(
        default=None, description="active_work, idle, no_workers or indeterminate"
    )
    ppe_observed: List[str] = Field(
        default_factory=list,
        description="Protective equipment being worn: helmet, hi_vis_vest, gloves, boots, mask. "
                    "Empty when nobody is wearing any.",
    )
    model: Optional[str] = Field(default=None, description="Vision model that answered")
    indexed: bool = Field(default=False, description="Whether the description was embedded and stored")
    scene_vector_id: Optional[str] = Field(default=None, description="Id of the scene vector")
    scene_text: Optional[str] = Field(
        default=None, description="The sentence that was embedded as the scene vector"
    )
    recorded: bool = Field(
        default=False, description="Whether the answers were written to the scene CSV"
    )
    fields: Dict[str, Any] = Field(
        default_factory=dict,
        description="The full image-fields questionnaire: subject, materials, signage, "
                    "brands, people, capture conditions and tamper signals. See "
                    "docs/image_fields.md. The nine fields above are aliases into this.",
    )
    message: Optional[str] = None


class EmbedResult(BaseModel):
    image_id: str
    status: str = Field(..., description="success or error")
    message: Optional[str] = None
    dimensions: Optional[int] = None
    source_url: Optional[str] = Field(
        default=None, description="The URL this image was downloaded from"
    )
    url: Optional[str] = Field(
        default=None,
        description="Where the image can be fetched: the source URL when no local copy "
                    "was kept (the default for the main API), otherwise this server's file route",
    )
    stored: bool = Field(
        default=False, description="A copy of the bytes was written to this server's disk"
    )
    filename: Optional[str] = Field(
        default=None, description="What that copy is called, under IMAGE_STORAGE_PATH"
    )
    scene: Optional[SceneReport] = None
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this image")


class EmbedResponse(BaseModel):
    results: List[EmbedResult]
    total_processed: int
    total_failed: int
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for the batch")


# --- API 2: matching --------------------------------------------------------


class UploadedImageRef(BaseModel):
    """The image that was just submitted to /match."""

    image_id: str
    url: Optional[str] = Field(default=None, description="Link to the uploaded image, if it was stored")
    stored: bool = Field(..., description="Whether the uploaded file was persisted")
    indexed: bool = Field(..., description="Whether it was also added to the searchable index")


class SceneComparison(BaseModel):
    """How the uploaded image's scene answers line up with a match's.

    Two independent readings, deliberately not merged into one number here:
    `scene_score` is semantic (cosine between the two descriptions) and
    `agreement` is literal (how many structured fields are equal).
    """

    image_score: float = Field(..., description="Image-vector similarity (0-1)")
    scene_score: Optional[float] = Field(
        default=None, description="Cosine between the two scene descriptions, if the match has one"
    )
    agreement: Optional[float] = Field(
        default=None, description="Fraction of the structured fields that agree (0-1)"
    )
    combined_score: float = Field(..., description="Image and scene evidence blended; the ranking key")
    matched_fields: List[str] = Field(default_factory=list)
    differing_fields: List[str] = Field(default_factory=list)


class IngestRecord(BaseModel):
    """What was recorded when this image was ingested.

    Read straight off the vector's own metadata, which ingestion writes as a
    complete record rather than a pointer to one. So a match answers "where did
    this image come from, when, and what did indexing it cost" without a second
    lookup, and without a local file having to exist.
    """

    ingested_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    source_url: Optional[str] = Field(
        default=None, description="The link the image was downloaded from"
    )
    mime_type: Optional[str] = None
    content_sha256: Optional[str] = Field(
        default=None, description="Hash of the bytes; identifies the picture independent of its URL"
    )
    size_bytes: int = 0
    dimensions: int = Field(default=0, description="Length of the stored image vector")
    stored_locally: bool = Field(
        default=False, description="Whether a copy of the bytes was kept on this server"
    )
    filename: Optional[str] = Field(default=None, description="That copy's name, when there is one")
    scene_status: Optional[str] = Field(
        default=None, description="Outcome of the vision probe at ingest time"
    )
    scene_indexed: bool = Field(
        default=False, description="Whether the description was embedded as its own vector"
    )
    scene_vector_id: Optional[str] = None
    vision_model: Optional[str] = None
    usage: Optional[UsageReport] = Field(
        default=None, description="Tokens and dollars this image cost to ingest"
    )


class MatchedImageRef(BaseModel):
    """An image from the database that resembles the uploaded one."""

    image_id: str
    url: Optional[str] = Field(default=None, description="Link to the matched image in the database")
    score: float = Field(..., description="Similarity score (0-1); higher is more similar")
    metadata: Optional[Dict[str, Any]] = None
    ingest: Optional[IngestRecord] = Field(
        default=None,
        description="The ingest that put this image in the database: its source URL, "
                    "when it was indexed, and what that cost",
    )
    scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model recorded about this stored image"
    )
    comparison: Optional[SceneComparison] = Field(
        default=None, description="Scene-level comparison against the upload"
    )
    same_url: bool = Field(
        default=False,
        description="This candidate came from the very link being checked -- it is already "
                    "in the corpus, and what the search found is the image itself, not a "
                    "duplicate of it. Set only when the score is 0.99 or better AND the "
                    "source URLs are equal: identity is the claim, so the similarity has to "
                    "support it. Decided on the URL and never on the image id, because an "
                    "image is filed under a hash of its own bytes -- so a *different* link "
                    "carrying the same photograph has the same id and is a real duplicate.",
    )


class MatchResponse(BaseModel):
    uploaded_image: UploadedImageRef
    match: Optional[MatchedImageRef] = Field(default=None, description="Best match, or null if the database is empty")
    alternatives: List[MatchedImageRef] = Field(default_factory=list, description="Next-best matches")
    query_scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model read off the uploaded image"
    )
    ranked_by: str = Field(
        default="image",
        description='"image" for image similarity alone, "combined" when scene evidence re-ranked the list',
    )
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this call")


# --- Main API ----------------------------------------------------------------


class QueryImageRef(BaseModel):
    """The image a main-API match request was asked about.

    Nothing here is persisted: a match is a read against the corpus, so the
    query image is embedded, compared and dropped. `image_id` is the content
    hash, which is what the same picture *would* be filed under had it been
    ingested -- useful for correlating a check with a later ingest.
    """

    image_id: str = Field(..., description="Content hash of the submitted image; not stored")
    source: str = Field(..., description='"upload" or "url"')
    source_url: Optional[str] = Field(default=None, description="The URL it was downloaded from")


class MainMatchResponse(BaseModel):
    """Result of checking one image against the corpus.

    `primary_match` is deliberately null when nothing cleared the threshold.
    A best hit at 0.7 is not "the match", and showing it beside the query
    invites the reader to conclude the two are the same picture. The
    candidates are still returned in `alternatives`, so nothing is hidden --
    only the claim that one of them is *the* answer is withheld.
    """

    query: QueryImageRef
    primary_match_found: bool = Field(
        ..., description="Whether any candidate cleared the threshold"
    )
    primary_match: Optional[MatchedImageRef] = Field(
        default=None, description="The match, when one cleared the threshold; otherwise null"
    )
    alternatives: List[MatchedImageRef] = Field(
        default_factory=list,
        description="Remaining candidates. When no primary was found, every candidate "
                    "is listed here, best first.",
    )
    best_score: Optional[float] = Field(
        default=None, description="Image-vector score of the top-ranked candidate, whether or not it passed"
    )
    threshold: float = Field(..., description="The bar that had to be cleared")
    message: str = Field(..., description="Plain-language statement of the outcome")
    query_scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model read off the submitted image"
    )
    ranked_by: str = Field(
        default="image",
        description='"image" for image similarity alone, "combined" when scene evidence re-ranked the list',
    )
    total_candidates: int = 0
    match_id: Optional[str] = Field(
        default=None,
        description="Key of this check in the match log; every candidate above has a row "
                    "under it. Null when match logging is off.",
    )
    query_indexed: bool = Field(
        default=False,
        description="Whether `index_query` was asked for and succeeded, so the query is "
                    "now in the corpus under `query.image_id`",
    )
    self_match: bool = Field(
        default=False,
        description="The reported match is this same link, already in the corpus -- the "
                    "image found itself, which is not a duplicate. Nothing was dropped or "
                    "re-ranked to establish this: the search ran as it always does and the "
                    "URLs were compared afterwards. `alternatives[0]` is the closest OTHER "
                    "image, which is the number that actually answers the question.",
    )
    from_record: bool = Field(
        default=False,
        description="This answer was read back from the match log, not recomputed: the "
                    "same link had been checked before, so nothing was downloaded, "
                    "embedded or billed. `checked_at` is when the answer was actually "
                    "produced, and `usage` is zero because this call spent nothing.",
    )
    checked_at: Optional[str] = Field(
        default=None,
        description="When the check that produced this answer ran. Null on a fresh "
                    "check, where the answer is from this moment.",
    )
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this call")


# --- Search -----------------------------------------------------------------


class SearchResultItem(BaseModel):
    image_id: str
    score: float = Field(..., description="Similarity score (0-1)")
    metadata: Optional[Dict[str, Any]] = None
    url: Optional[str] = None
    scene: Optional[SceneReport] = Field(
        default=None, description="The image's recorded scene answers, joined by image_id"
    )


class SearchResponse(BaseModel):
    query_image_id: Optional[str] = None
    results: List[SearchResultItem]
    total_results: int


# --- Fraud detection ---------------------------------------------------------


class NeighbourRef(BaseModel):
    """A database image the check compared the submission against."""

    image_id: str
    url: Optional[str] = None
    score: float = Field(..., description="Cosine similarity (0-1); higher is more alike")
    distance_m: Optional[float] = Field(default=None, description="Metres between the two GPS fixes")
    post_user: Optional[str] = None
    dealer_id: Optional[str] = None
    entry_timestamp: Optional[str] = None


class FraudFinding(BaseModel):
    code: str = Field(..., description="Machine-readable finding code")
    stage: str = Field(..., description="Which of the four checks produced it")
    message: str
    score: float
    neighbours: List[NeighbourRef] = Field(default_factory=list)


class FraudCheckResponse(BaseModel):
    verdict: str = Field(..., description="clean, alert or duplicate")
    image_id: str
    url: Optional[str] = None
    stored: bool = Field(..., description="Whether this call actually persisted the image")
    indexed: bool = Field(..., description="Whether it was added to the searchable index")
    findings: List[FraudFinding] = Field(default_factory=list)
    stages_run: List[str] = Field(default_factory=list)
    stage_details: Dict[str, Any] = Field(default_factory=dict)
    scene: Optional[SceneReport] = Field(
        default=None, description="Vision probe result, when the image was indexed"
    )


# --- Management -------------------------------------------------------------


class ImageDetail(BaseModel):
    image_id: str
    url: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    scene: Optional[Dict[str, Any]] = Field(
        default=None, description="The image's row from the scene CSV, joined by image_id"
    )


class DeleteResponse(BaseModel):
    image_id: str
    deleted: bool


class ClearResponse(BaseModel):
    """Outcome of wiping the database."""

    deleted_embeddings: int
    deleted_files: int
    deleted_scene_embeddings: int = 0
    deleted_scene_records: int = 0
    deleted_url_records: int = 0
    deleted_match_records: int = 0
    index: str


class StatsResponse(BaseModel):
    total_embeddings: int
    index: str
    dimension: int
    total_scene_embeddings: int = Field(
        default=0, description="Scene-description vectors, held in their own namespace"
    )
    total_scene_records: int = Field(
        default=0, description="Rows in the scene CSV; should track the scene vectors"
    )
    total_tokens: int = Field(default=0, description="Tokens spent on everything ingested so far")
    total_cost_usd: float = Field(default=0.0, description="Dollars spent on everything ingested so far")
    avg_tokens_per_image: float = 0.0
    avg_cost_per_image_usd: float = 0.0


# --- The corpus, in aggregate -------------------------------------------------


class MixSlice(BaseModel):
    """One share of a whole -- a subject, or a line of the bill."""

    key: str = Field(..., description="The value counted, e.g. construction_site")
    label: str = Field(..., description="The same value, written for a person")
    count: int = Field(default=0, description="Images with this value; 0 for a cost line")
    value: float = Field(default=0.0, description="Tokens or dollars, for a cost line")
    share: float = Field(..., description="Fraction of the whole, 0-1")


class CorpusReport(BaseModel):
    """What the index holds, and what putting it there cost.

    Read from the scene CSV rather than from Pinecone: the questions this
    answers -- what are these pictures *of*, and where did the money go -- are
    questions about the readable side of the corpus, and a vector database
    cannot answer either without downloading every vector.
    """

    total_images: int = Field(default=0, description="Rows in the scene CSV")
    total_embeddings: int = Field(default=0, description="Image vectors in the index")
    total_scene_embeddings: int = Field(default=0, description="Scene vectors in the index")
    dimension: int = 0
    index: str = ""
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    avg_tokens_per_image: float = 0.0
    avg_cost_per_image_usd: float = 0.0
    field_count: int = Field(default=0, description="Metafields read per image")
    subject_mix: List[MixSlice] = Field(
        default_factory=list, description="primary_subject, most common first"
    )
    cost_mix: List[MixSlice] = Field(
        default_factory=list, description="Where the money went, largest line first"
    )


# --- The visit database -------------------------------------------------------


class VisitLinksResponse(BaseModel):
    """How many selfie links match a window, and what ingesting them would cost.

    The count the Ingest screen shows before anything is spent. `limit` is the
    caller's own cap echoed back, and `selected` is the smaller of the two --
    the number the estimate is actually multiplied by.
    """

    total: int = Field(..., description="Links in the window, before the limit")
    selected: int = Field(..., description="How many would be ingested: min(total, limit)")
    limit: int = 0
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    post_user: Optional[str] = None
    scene: bool = Field(default=True, description="Whether the estimate includes the vision probe")
    expected_cost_usd: float = Field(
        default=0.0, description="`selected` images at the measured mean"
    )
    worst_case_cost_usd: float = Field(
        default=0.0, description="`selected` images with every answer truncating and retrying"
    )
    cost_per_image_usd: float = 0.0


class VisitCheckCandidate(BaseModel):
    """One image a check was compared against, whether or not it cleared the bar.

    The threshold decides the *flag*, never what comes back: a run that reports
    only its winners is a run whose "not found" rows cannot be reviewed, and the
    closest thing in the corpus at 0.87 is exactly what a reviewer wants to see
    before accepting a visit. So every candidate considered is returned, best
    first, and `is_primary` marks the one that cleared the bar -- if any did.
    """

    rank: int = Field(..., description="Position in the ranking, 0 is closest")
    image_id: str
    url: Optional[str] = Field(default=None, description="Where this candidate's bytes are")
    score: float = Field(..., description="Image-vector similarity (0-1)")
    is_primary: bool = Field(
        default=False, description="This is the candidate that cleared the threshold"
    )
    in_corpus: bool = Field(
        default=True,
        description="False when this candidate is another link in the same run rather than "
                    "an indexed image -- it has no ingest record because it was never ingested",
    )
    ingested_at: Optional[str] = None
    scene_score: Optional[float] = None
    agreement: Optional[float] = None
    combined_score: Optional[float] = None


class VisitCheckResult(BaseModel):
    """One link from the visit database, checked against the corpus and the run.

    The summary fields (`best_score`, `closest_*`) describe rank 0; `candidates`
    is the whole list that was considered, best first. Both are here because they
    answer different questions -- "was this already submitted" is a column in a
    table of 250 rows, and "what did you compare it against" is what a reviewer
    opens one row to see.

    `match_id` is the same check's key in the match log, where the same candidates
    are stored one per row: `GET /main/matches?match_id=` is the durable copy.
    """

    source_url: str
    status: str = Field(..., description='"checked", or "error" when the link would not download')
    query_image_id: str = Field(
        default="", description="Content hash of the checked image; it was not stored"
    )
    verdict: str = Field(default="", description='"match" or "no_match"; blank when the fetch failed')
    primary_match_found: bool = Field(
        default=False, description="This picture was already submitted, at or above the threshold"
    )
    matched_in: str = Field(
        default="",
        description='Where the match was found: "corpus" for an image already indexed, '
                    '"batch" for another link in this same run -- one photograph submitted '
                    "for two visits in the same window, which the corpus search cannot see "
                    "because a check indexes nothing -- or \"self\" when the link found its "
                    "OWN copy in the corpus, which is the image itself and not a duplicate "
                    "of anything. Blank when nothing matched.",
    )
    self_match: bool = Field(
        default=False,
        description="This link found its own already-indexed copy. Not counted as flagged: "
                    "the search really did clear the bar, and the row says so, but "
                    '"already submitted" has to mean a different picture. The closest '
                    "genuine candidate is the next one down in `candidates`.",
    )
    best_score: Optional[float] = Field(
        default=None, description="Image-vector score of the closest candidate, pass or fail"
    )
    threshold: float = Field(default=0.0, description="The bar this check was decided at")
    closest_image_id: str = Field(default="", description="The closest candidate in the corpus")
    closest_url: Optional[str] = Field(
        default=None, description="Where that candidate's bytes still live"
    )
    closest_ingested_at: Optional[str] = None
    scene_score: Optional[float] = None
    agreement: Optional[float] = None
    combined_score: Optional[float] = None
    total_candidates: int = 0
    candidates: List[VisitCheckCandidate] = Field(
        default_factory=list,
        description="Every image this check was compared against, best first -- not only the "
                    "ones that cleared the threshold. Empty only when the corpus held nothing.",
    )
    ranked_by: str = ""
    indexed: bool = Field(
        default=False, description="This image was written into the corpus after being checked"
    )
    indexed_image_id: str = Field(
        default="", description="The id it was filed under -- a hash of its own bytes"
    )
    index_message: str = Field(
        default="",
        description="Why indexing failed, when it did. The check itself still stands: the "
                    "answer was given before the write was attempted.",
    )
    stored_locally: bool = Field(
        default=False,
        description="A copy of the bytes was kept on this server's disk. Written as soon as "
                    "the download succeeded -- before the search, unlike the vector -- so a "
                    "run whose model calls then failed still has the picture.",
    )
    stored_filename: str = Field(
        default="", description="What that copy is called, under IMAGE_STORAGE_PATH"
    )
    local_url: Optional[str] = Field(
        default=None, description="This server's route to that copy; null when none was kept"
    )
    match_id: Optional[str] = Field(
        default=None, description="Key of this check in the match log; null when logging is off"
    )
    usage: Optional[UsageReport] = None
    message: str = ""


class VisitCheckResponse(BaseModel):
    """The outcome of checking a window of visit selfies against the corpus.

    The same window as `DbIngestResponse`, read the same way and priced by the
    same code -- but **nothing is indexed**. Every link is embedded, compared
    and dropped; what persists is the check itself, one row per candidate in the
    match log, which is what the Fraud results screen then reads.

    `match_ids` is the run's own handle on that log: it is what lets a screen
    show "the results of *this* run" rather than every check ever made.
    """

    dry_run: bool = False
    window: VisitLinksResponse
    urls: List[str] = Field(
        default_factory=list, description="The links read, newest first"
    )
    results: List[VisitCheckResult] = Field(default_factory=list)
    threshold: float = Field(default=0.0, description="The bar every check in this run was decided at")
    total_checked: int = 0
    total_flagged: int = Field(
        default=0,
        description="Checks whose closest candidate cleared the threshold, wherever it was "
                    "found: the sum of `total_in_corpus` and `total_batch_duplicates`",
    )
    total_in_corpus: int = Field(
        default=0, description="Flagged against an image the corpus already holds"
    )
    total_batch_duplicates: int = Field(
        default=0,
        description="Flagged against another link in this same run -- one photograph "
                    "submitted for two visits inside the window. Invisible to the corpus "
                    "search, because a check indexes nothing.",
    )
    total_self_matches: int = Field(
        default=0,
        description="Links that found their own already-indexed copy. Excluded from "
                    "`total_flagged` and `total_in_corpus`: the image finding itself is not "
                    "a duplicate. Usually means an earlier run indexed the link while the "
                    "URL log was off, so `skip_seen` had nothing to skip on.",
    )
    batch_compared: bool = Field(
        default=True,
        description="Whether the run's images were compared against each other. False when "
                    "the run was larger than BATCH_COMPARE_MAX, in which case duplicates "
                    "inside the window were not looked for.",
    )
    indexed: bool = Field(
        default=True, description="Whether this run wrote its images into the corpus"
    )
    total_indexed: int = Field(
        default=0,
        description="Images written into the corpus after being checked. This is what makes "
                    "the check cumulative -- without it the corpus stays empty and every "
                    "later window comes back clean too.",
    )
    total_index_failed: int = Field(
        default=0,
        description="Checked, but could not be written. The check still stands: the answer "
                    "was given before the write was attempted.",
    )
    stored_files: bool = Field(
        default=False, description="Whether this run was asked to keep a local copy of each image"
    )
    total_stored: int = Field(
        default=0,
        description="Local copies written, under IMAGE_STORAGE_PATH. Counted separately from "
                    "`total_indexed` because the two saves are independent: the file is "
                    "written when the download succeeds, the vector only after the search.",
    )
    total_clear: int = Field(default=0, description="Checks that found nothing above it")
    total_failed: int = Field(default=0, description="Links that would not download")
    stopped_early: bool = Field(
        default=False, description="True when the cost ceiling ended the run before the list did"
    )
    skipped: int = Field(default=0, description="Links the ceiling would not admit")
    duplicates_ignored: int = Field(
        default=0,
        description="Links that were not checked because the same URL was already in the run "
                    "or already in the URL log. Nothing was fetched or embedded for them.",
    )
    match_ids: List[str] = Field(
        default_factory=list, description="Every check this run wrote to the match log"
    )
    usage: Optional[UsageReport] = None
    message: str = ""


class DbIngestResponse(BaseModel):
    """The outcome of a run driven from the visit database.

    `EmbedResponse` plus what the run *chose* to do: which window it read, how
    many links the ceiling admitted, and whether it stopped early. A dry run
    fills in everything except `results`, which stays empty because nothing was
    fetched.
    """

    dry_run: bool = False
    reset: bool = Field(default=False, description="Whether the index was emptied first")
    window: VisitLinksResponse
    urls: List[str] = Field(
        default_factory=list, description="The links read, newest first, before any were dropped"
    )
    results: List[EmbedResult] = Field(default_factory=list)
    total_processed: int = 0
    total_failed: int = 0
    stopped_early: bool = Field(
        default=False, description="True when the cost ceiling ended the run before the list did"
    )
    skipped: int = Field(default=0, description="Links the ceiling would not admit")
    usage: Optional[UsageReport] = None
    message: str = ""


# --- Scene records ------------------------------------------------------------


class SceneRecord(BaseModel):
    """One row of the scene CSV -- the readable side of a vector.

    Extra keys are allowed through so a column added to the CSV shows up in
    the API without a schema change.
    """

    model_config = {"extra": "allow"}

    image_id: str
    created_at: Optional[str] = None
    people_count: Optional[int] = None
    scene: Optional[str] = None
    construction_state: Optional[str] = None
    summary: Optional[str] = None
    equipment: List[str] = Field(default_factory=list)
    materials: List[str] = Field(default_factory=list)
    activity_level: Optional[str] = None
    ppe_observed: List[str] = Field(default_factory=list)
    scene_text: Optional[str] = None
    scene_vector_id: Optional[str] = None
    scene_indexed: bool = False
    vision_model: Optional[str] = None
    total_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    url: Optional[str] = None


class SceneRecordsResponse(BaseModel):
    records: List[SceneRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict, description="Token and cost totals across every row"
    )


class UrlRecord(BaseModel):
    """One row of `image_urls` -- a link that was submitted, and what it became.

    Extra keys are allowed through so a column added to the table shows up in
    the API without a schema change.
    """

    model_config = {"extra": "allow"}

    url_sha256: str = Field(..., description="Key of the row: SHA-256 of the URL")
    source_url: str
    image_id: str = Field(
        default="", description="Join key to the vectors and the scene CSV; blank if the fetch failed"
    )
    ingested_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    status: str = Field(default="", description="success or error")
    message: str = ""
    mime_type: str = ""
    content_sha256: str = ""
    size_bytes: int = 0
    vector_indexed: bool = False
    scene_indexed: bool = False
    dimensions: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    metadata_json: str = ""
    url: Optional[str] = Field(
        default=None,
        description="Link to a local copy, if STORE_IMAGE_FILES kept one; the image itself "
                    "is at source_url",
    )


class UrlRecordsResponse(BaseModel):
    records: List[UrlRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict, description="Counts, tokens and cost across every row"
    )
    table: Optional[str] = Field(
        default=None, description="The MySQL table these rows were read from"
    )


class MatchRecord(BaseModel):
    """One row of `image_matches` -- one candidate, in one check.

    The rows of a single check share `match_id` and differ by `candidate_rank`,
    0 first. Extra keys are allowed through so a column added to the table shows
    up in the API without a schema change.
    """

    model_config = {"extra": "allow"}

    match_row_id: str = Field(..., description="Key of the row: hash of match_id and rank")
    match_id: str = Field(default="", description="Groups every candidate of one check")
    checked_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    query_image_id: str = Field(
        default="", description="Content hash of the submitted image; it was not stored"
    )
    query_url: str = ""
    query_scene: str = ""
    query_construction_state: str = ""
    candidate_rank: int = Field(default=0, description="Position in the ranking, 0 first")
    is_primary: bool = Field(
        default=False, description="This candidate was reported as the match"
    )
    candidate_image_id: str = Field(
        default="", description="Join key to the vectors, the scene CSV and the URL log"
    )
    candidate_url: str = ""
    same_url: bool = Field(
        default=False,
        description="This candidate is the very link that was checked -- the image found "
                    "itself in the corpus, which is not a duplicate of anything. Derived "
                    "when the row is read, not stored, so rows logged before this existed "
                    "answer it too; the log itself is an audit record and is not rewritten. "
                    "True only at a score of 0.99 or better, and decided on the URL rather "
                    "than the image id, because ids are content hashes: a *different* link "
                    "holding the same photograph shares the id and is a real duplicate.",
    )
    candidate_scene: str = ""
    candidate_construction_state: str = ""
    candidate_ingested_at: str = ""
    image_score: float = 0.0
    scene_score: float = 0.0
    agreement: float = 0.0
    combined_score: float = 0.0
    threshold: float = 0.0
    primary_match_found: bool = False
    verdict: str = Field(default="", description="match or no_match")
    ranked_by: str = ""
    matched_fields: List[str] = Field(default_factory=list)
    differing_fields: List[str] = Field(default_factory=list)
    total_candidates: int = 0
    total_tokens: int = Field(default=0, description="For the whole check, not this row")
    cost_usd: float = Field(default=0.0, description="For the whole check, not this row")
    message: str = ""
    metadata_json: str = ""


class MatchRecordsResponse(BaseModel):
    records: List[MatchRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict,
        description="Checks run, how many found their image, and what the checking cost",
    )
    table: Optional[str] = Field(
        default=None, description="The MySQL table these rows were read from"
    )
