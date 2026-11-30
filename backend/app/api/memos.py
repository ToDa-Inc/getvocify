"""
Voice memo API endpoints
"""

import asyncio
import logging
import time
from httpcore import ReadError as HttpcoreReadError
from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException, Query, status, Body
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse
from uuid import UUID
from typing import Annotated, Literal, Optional, List, Union
from app.services.usage import scoped
from app.deps import get_supabase, get_user_id
from app.services.activity_scope import (
    UnknownCompanyAuthor,
    can_view_company_activity,
    company_user_ids,
    effective_visibility,
    load_viewer_scope,
    readable_memo_or_none,
    resolve_list_user_ids,
)
from app.services.captures import (
    INTERACTION_KINDS,
    MEMO_PIPELINE_STATUSES,
    insert_memo_row,
    interaction_kind_filter,
    interaction_kind_of,
)
from app.services.handoff_visibility import (
    handoff_sdr_map_for_viewer,
    sdr_ids_for_contact,
)
from app.services.followup import schedule_followup
from app.services.crm_identity import crm_identity, with_crm_identity, without_rep_as_contact
from app.services.pipeline_lease import update_memo_row
from app.services.preview_cache import PreviewCache, memo_fingerprint
from app.services.followup_logic import SKIPPED_SCREENING
from app.services.storage import StorageService
from app.services.memo_playback import can_retranscribe, recording_path_for_memo, sign_memo_audio
from app.services.extraction import USER_NOTES_MAX_CHARS, ExtractionService
from app.services.glossary import GlossaryService
from app.services.crm_updates import CRMUpdatesService
from app.services.crm_config import CRMConfigurationService
from app.services.commitment_tasks import TASK_CRMS, preview_kwargs as commitment_preview_kwargs, proposes_tasks
from app.services.deal_stage_confirm import preview_stage_kwargs
from app.services.memo_approval import approve_memo_core, CRMSyncError
from app.services.preview_targets import open_linked_deal_ids, resolve_preview_deal_selection
from app.services.call_targets import ALL as CALL_TARGETS, targets_for as call_targets_for
from app.services.hubspot.preview import replay_written_fields
from app.services.memo_crm import get_memo_crm_or_none_with_hubspot_refresh
from app.services.hubspot import HubSpotClient, SyncResult
from app.services.hubspot.deal_field_names import normalize_hubspot_allowed_deal_fields
from app.models.memo import Memo, MemoCreate, MemoUpdate, UploadResponse, MemoExtraction, ApproveMemoRequest, RecordOutcomeRequest
from app.api import after_call as after_call_api
from app.services import after_call
from app.models.crm_update import CRMUpdate
from app.models.approval import ApprovalPreview, DealMatch, PreviewRequest
from app.logging_config import log_domain, DOMAIN_MEMO
from app.metrics import record_transcription_duration
from supabase import Client
from typing import Optional, List
from datetime import datetime, timedelta, timezone


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/memos", tags=["memos"])


_DEAL_STAGE_INFERENCE_HINT = (
    "Infer which pipeline stage this deal should be in based on what was actually "
    "discussed (e.g. a demo was scheduled -> appointment stage; a contract was sent "
    "-> contract stage; they just said thanks with no forward motion -> leave as-is). "
    "Only set this if the conversation clearly implies a stage; return null rather "
    "than guessing."
)


def _require_readable_memo(supabase: Client, memo_id: str, user_id: str) -> dict:
    """Approve/preview: never a handoff read. These write to the memo (matched_deal_*,
    approval, CRM sync) - T4/D8 only grants the AE a *read* of the SDR's memo, not a hand
    on its approval/CRM flow. See _require_viewable_memo below for that read.

    visibility=team is read-only too (D3): it is deliberately not passed here, so a
    teammate with company-wide read never approves, previews or pushes another rep's
    memo - same rule as memo_approval.approve_memo_core."""
    result = supabase.table("memos").select("*").eq("id", str(memo_id)).execute()
    rows = result.data or []
    membership, members, _authors = load_viewer_scope(supabase, user_id)
    memo_data = readable_memo_or_none(
        rows[0] if rows else None,
        viewer_id=user_id,
        viewer_role=membership.role if membership else None,
        member_ids=company_user_ids(members),
    )
    if not memo_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    return memo_data


def _active_handoff_sdr_ids_for_contact(
    supabase: Client,
    *,
    membership,
    members: list[dict],
    contact_id: Optional[str],
    viewer_id: str,
) -> set[str]:
    """T4/D8, gated to callers that actually need it: the still-active SDR(s) a handoff
    makes contact_id's memos readable from, for this viewer as AE. Never queries
    deal_handoffs at all without a contact_id to key on."""
    if not contact_id:
        return set()
    handoff_map = handoff_sdr_map_for_viewer(
        supabase,
        company_id=membership.company_id if membership else None,
        viewer_id=viewer_id,
    )
    sdr_ids = sdr_ids_for_contact(handoff_map, contact_id)
    if not sdr_ids:
        return set()
    active_ids = {
        str(member.get("user_id"))
        for member in members
        if member.get("user_id") and (member.get("status") or "active") == "active"
    }
    return sdr_ids & active_ids


def _require_viewable_memo(supabase: Client, memo_id: str, user_id: str) -> tuple[dict, dict[str, dict]]:
    """GET /memos/{id}: read-only, so (unlike _require_readable_memo above) this also
    honours a handoff - T4/D8, an AE reads the SDR's memo for a contact handed off to
    them. The handoff lookup only runs when the memo isn't already readable without it
    (own memo, or a manager/team-visibility teammate) - never a needless query. Returns
    the memo row plus the company's authors-by-user_id, since the caller needs both."""
    result = supabase.table("memos").select("*").eq("id", str(memo_id)).execute()
    rows = result.data or []
    memo_data = rows[0] if rows else None
    membership, members, authors = load_viewer_scope(supabase, user_id)
    role = membership.role if membership else None
    visibility = effective_visibility(supabase, membership)
    readable = readable_memo_or_none(
        memo_data,
        viewer_id=user_id,
        viewer_role=role,
        member_ids=company_user_ids(members),
        viewer_visibility=visibility,
    )
    if not readable and memo_data:
        contact_id = str(memo_data.get("hubspot_contact_id") or "") or None
        sdr_ids = _active_handoff_sdr_ids_for_contact(
            supabase,
            membership=membership,
            members=members,
            contact_id=contact_id,
            viewer_id=user_id,
        )
        readable = readable_memo_or_none(
            memo_data,
            viewer_id=user_id,
            viewer_role=role,
            member_ids=company_user_ids(members),
            viewer_visibility=visibility,
            handoff_map={contact_id: sdr_ids} if contact_id else None,
        )
    if not readable:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    return readable, authors


async def _curated_field_specs_for_primary_crm(
    supabase: Client,
    user_id: str,
) -> Optional[list]:
    """
    Field specs for LLM extraction from the user's primary (or sole) CRM.

    Deal stage is always requested from the LLM, regardless of the user's Editable
    Fields selection: which stage a deal should be in is something to infer from the
    conversation on every memo, not a fixed field that has to be opted into - the
    user reviews and can change the AI's guess in the approval screen either way.
    """
    config_service = CRMConfigurationService(supabase)
    try:
        config = await config_service.get_configuration(user_id)
    except Exception:
        config = None
    if not config:
        return None
    allowed_fields = list(config.allowed_deal_fields or [])
    try:
        provider, conn = await get_memo_crm_or_none_with_hubspot_refresh(supabase, user_id)
    except HTTPException:
        return None
    if not provider:
        return None
    stage_field = "StageName" if (conn or {}).get("provider") == "salesforce" else "dealstage"
    if stage_field not in allowed_fields:
        allowed_fields.append(stage_field)
    try:
        get_specs = getattr(provider, "get_extraction_field_specs", None)
        if callable(get_specs):
            specs = await get_specs(
                allowed_deal_fields=allowed_fields,
                allowed_contact_fields=config.allowed_contact_fields,
                allowed_company_fields=config.allowed_company_fields,
                allowed_line_item_fields=getattr(config, "allowed_line_item_fields", None),
            )
        else:
            specs = await provider.get_curated_field_specs(allowed_fields)
    except Exception:
        return None
    for spec in specs:
        if spec.get("name") == stage_field:
            existing_desc = (spec.get("description") or "").strip()
            spec["description"] = (
                f"{_DEAL_STAGE_INFERENCE_HINT} {existing_desc}".strip()
                if existing_desc else _DEAL_STAGE_INFERENCE_HINT
            )
    return specs


def _memo_from_row(
    memo_data: dict,
    author: Optional[dict] = None,
    *,
    supabase: Optional[Client] = None,
) -> Memo:
    """Build Memo from DB row, with defensive handling for malformed data."""
    extraction = memo_data.get("extraction")
    if extraction is not None and isinstance(extraction, dict):
        try:
            MemoExtraction.model_validate(extraction)
        except Exception as e:
            logger.warning("Memo %s has malformed extraction, omitting: %s", memo_data.get("id"), e)
            extraction = None
    try:
        return Memo(
            id=memo_data["id"],
            userId=memo_data["user_id"],
            authorName=(author or {}).get("name"),
            authorEmail=(author or {}).get("email"),
            audioUrl=sign_memo_audio(memo_data, supabase) if supabase is not None else (memo_data.get("audio_url") or ""),
            # NULL on some rows (a capture that never measured its audio): 0, not a failed list.
            audioDuration=memo_data.get("audio_duration") or 0.0,
            status=memo_data["status"],
            transcript=memo_data.get("transcript"),
            transcriptConfidence=memo_data.get("transcript_confidence"),
            extraction=extraction,
            errorMessage=memo_data.get("error_message"),
            createdAt=memo_data["created_at"],
            processedAt=memo_data.get("processed_at"),
            approvedAt=memo_data.get("approved_at"),
            pipelineMeta=memo_data.get("pipeline_meta") or None,
            source=memo_data.get("source") or memo_data.get("source_type"),
            hubspotEngagementId=memo_data.get("hubspot_engagement_id"),
            hubspotContactId=memo_data.get("hubspot_contact_id"),
            hubspotDealId=memo_data.get("hubspot_deal_id") or memo_data.get("matched_deal_id"),
            screeningOutcome=memo_data.get("screening_outcome"),
            interactionKind=interaction_kind_of(memo_data),
            salesMotionKey=memo_data.get("sales_motion_key"),
            userNotes=memo_data.get("user_notes"),
            attendees=memo_data.get("attendees") or [],
        )
    except Exception as e:
        logger.exception("Failed to build Memo from row %s: %s", memo_data.get("id"), e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load memo data",
        ) from e


def _call_date_from_memo(memo_data: Optional[dict]) -> Optional[str]:
    if not memo_data:
        return None
    meta = memo_data.get("transcript_stt_meta") or {}
    if isinstance(meta, dict) and meta.get("call_date"):
        return str(meta["call_date"])[:10]
    created = memo_data.get("created_at")
    return str(created)[:10] if created else None


def _type_chosen_on_the_island(pipeline_meta: Optional[dict]) -> bool:
    """The memo's type came from the call itself: the rep's pick (`manual`) or what the island
    showed when it ended (`live`)."""
    from app.services.playbooks.routing import PIN_META_KEY

    pin = pipeline_meta.get(PIN_META_KEY) if isinstance(pipeline_meta, dict) else None
    return isinstance(pin, dict) and pin.get("source") in ("manual", "live")


async def _read_call_first(
    supabase: Client,
    memo_id: str,
    transcript: str,
    *,
    profile: Optional[dict],
    call_date: Optional[str],
    speakers_verified: bool = False,
    memo: Optional[dict] = None,
) -> tuple[Optional[dict], str]:
    """C04 v8 pipeline (INTELLIGENCE_CALL_READING_ENABLED): read the call before the CRM pass,
    so the note and the fields know who said what and what kind of call it was. Off, or on any
    failure, the CRM pass runs exactly as before on the transcript it was given."""
    from app.services.feature_flags import is_enabled
    from app.services.intelligence.call_reading import read_call
    from app.services.intelligence.extract import CALL_READING_FLAG, call_context
    from app.services.llm import LLMClient

    try:
        if memo is None:
            rows = supabase.table("memos").select(
                "id,company_id,user_id,hubspot_contact_id,created_at,interaction_kind,source,source_type,pipeline_meta"
            ).eq("id", str(memo_id)).limit(1).execute().data or []
            memo = rows[0] if rows else {}
        if not memo or not is_enabled(supabase, memo.get("company_id"), CALL_READING_FLAG):
            return None, transcript
        if speakers_verified and _type_chosen_on_the_island(memo.get("pipeline_meta")):
            # The audio channels already say who spoke and the island already chose the type: the
            # reading would decide nothing extraction needs, and costs ~1.5 s before it can start.
            return None, transcript
        context = call_context(supabase, memo)
        if profile and profile.get("company_name") and not context.get("company_name"):
            context["company_name"] = profile["company_name"]
        from app.config import settings

        from app.services.playbooks.type_classifier import reading_playbooks

        reading, relabeled, _ = await read_call(
            transcript, LLMClient(), model=settings.INTELLIGENCE_MODEL,
            captured_at=str(call_date or memo.get("created_at") or ""),
            # The same read names the playbook the call was, from the company's own types.
            playbooks=reading_playbooks(memo.get("company_id"), kind=interaction_kind_of(memo), supabase=supabase, user_id=memo.get("user_id")),
            **context,
        )
        if reading is not None and speakers_verified:
            from app.services.intelligence.call_reading import keep_channel_roles, relabel, split_turns

            turns = split_turns(transcript)
            kept = keep_channel_roles(turns, reading)
            if kept is not reading:
                reading, relabeled = kept, relabel(turns, kept)
        if reading is not None and context.get("company_name"):
            reading = {**reading, "rep_company": context["company_name"]}
        return reading, relabeled
    except Exception:
        logger.warning("call reading before extraction failed", extra={"memo_id": str(memo_id)}, exc_info=True)
        return None, transcript


@scoped("extract")
async def extract_memo_async(
    memo_id: str,
    user_id: str,
    transcript: str,
    supabase: Client,
    extraction_service: ExtractionService,
    field_specs: Optional[list[dict]] = None,
    source_type: str = "voice_memo",
    run_id: Optional[str] = None,
    trigger: str = "extract",
    call_date: Optional[str] = None,
    existing_values: Optional[dict] = None,
    user_notes: Optional[str] = None,
):
    """
    Background task to extract structured data from pre-transcribed memo.
    source_type ('voice_memo' | 'meeting_transcript') adjusts LLM prompt context.
    """
    from datetime import datetime
    from app.services.pipeline_lease import (
        acquire_pipeline_run,
        release_pipeline_run,
        run_record,
        update_memo_row,
    )
    from app.services.pipeline_meta import persist_pipeline_meta, pipeline_run, record_stage

    stages: list = []
    owned = run_id is None
    started_perf = time.perf_counter()
    started_at = datetime.utcnow().isoformat()
    if owned:
        run_id = acquire_pipeline_run(supabase, memo_id, trigger)
        if not run_id:
            logger.info(
                "Extract skipped — lease held",
                extra=log_domain(DOMAIN_MEMO, "extract_lease_held", memo_id=memo_id, trigger=trigger),
            )
            return
    outcome = "ok"
    try:
        logger.info(
            "📝 Extract memo async started",
            extra=log_domain(DOMAIN_MEMO, "extract_async_started", memo_id=memo_id, user_id=user_id),
        )
        update_memo_row(supabase, memo_id, {
            "status": "extracting",
            "processing_started_at": datetime.utcnow().isoformat(),
        })

        glossary_service = GlossaryService(supabase)

        from app.services.extraction_context import load_product_context
        from app.services.session_entities import load_stt_profile
        from app.services.transcript_sanitize import (
            cancel_transcript_patch,
            extraction_complete_update,
            finish_transcript_patch,
            is_two_party_source,
            prepare_transcript_for_extraction,
            speakers_are_verified,
            start_transcript_patch,
        )
        from app.services.transcript_patch import fix_outputs

        fetched = (
            supabase.table("memos")
            # Everything the extraction, its context and the call reading read of the memo, in one read.
            .select(
                "id,company_id,user_id,transcript_stt_meta,created_at,source,source_type,interaction_kind,"
                "hubspot_contact_id,hubspot_deal_id,matched_deal_id,pipeline_meta"
            )
            .eq("id", memo_id)
            .limit(1)
            .execute()
        )
        memo_row = (fetched.data or [None])[0]
        if call_date is None:
            call_date = _call_date_from_memo(memo_row)

        with pipeline_run(run_id=run_id, trigger=trigger) as stages:
            t_context = time.perf_counter()
            # Independent reads, at the same time and off the event loop (each is a blocking
            # Supabase round trip); the CRM's current values are read alongside them.
            from app.services.extraction_context import load_existing_crm_values

            reads = [
                asyncio.to_thread(glossary_service.user_glossary, user_id),
                asyncio.to_thread(load_stt_profile, supabase, user_id),
                asyncio.to_thread(load_product_context, supabase, user_id),
            ]
            if existing_values is None:
                reads.append(load_existing_crm_values(supabase, user_id, memo_row, field_specs))
            glossary, profile, product_context, *crm_values = await asyncio.gather(*reads)
            if existing_values is None:
                existing_values = crm_values[0]
            record_stage(
                "context",
                t_context,
                glossary_terms=len(glossary or []),
                has_product_context=bool((product_context or "").strip()),
            )
            stored_transcript = transcript
            extra_names = [profile.get("full_name"), profile.get("company_name")]
            two_party = is_two_party_source(source_type)
            verified = speakers_are_verified((memo_row or {}).get("transcript_stt_meta"))
            t_rules = time.perf_counter()
            clean, glossary_text = prepare_transcript_for_extraction(
                transcript, glossary, existing_values,
                extra_names=extra_names, two_party=two_party, speakers_verified=verified,
            )
            rules_ms = round((time.perf_counter() - t_rules) * 1000)
            # The LLM repair of misheard words (~1s) runs while the call is read and extracted
            # (~3s): extraction reads the rule-cleaned text, the repair is applied to the stored
            # transcript and to what extraction wrote, and the memo is ready when all are done.
            patch_task = start_transcript_patch(
                clean, glossary, existing_values, extra_names, two_party=two_party,
            )
            # The contact's name and company as the CRM has them (~0.4 s of HubSpot reads) only
            # depend on the contact: read while the model writes, not after it.
            identity_task = asyncio.create_task(
                crm_identity(supabase, user_id, (memo_row or {}).get("hubspot_contact_id"))
            )
            try:
                t_reading = time.perf_counter()
                call_reading, for_extraction = await _read_call_first(
                    supabase, memo_id, clean, profile=profile, call_date=call_date,
                    speakers_verified=verified, memo=memo_row,
                )
                record_stage("reading", t_reading, applied=call_reading is not None)
                extraction = await extraction_service.extract(
                    for_extraction,
                    field_specs,
                    glossary_text=glossary_text,
                    source_context=source_type,
                    product_context=product_context,
                    existing_values=existing_values,
                    call_date=call_date,
                    call_reading=call_reading,
                    user_notes=user_notes,
                )
            except BaseException:
                cancel_transcript_patch(patch_task)
                identity_task.cancel()
                raise
            patched = await finish_transcript_patch(patch_task, rules_ms=rules_ms)
            edits = patched.edits if patched else []
            transcript = patched.text if patched else clean
            if transcript != stored_transcript:
                # What the reviewer reads is what extraction read, with the misheard words fixed.
                update_memo_row(supabase, memo_id, {"transcript": transcript})
            extraction_data = fix_outputs(extraction.model_dump(), edits)
            call_reading = fix_outputs(call_reading, edits)
            # The salesperson is never the contact; then a call on a CRM contact is named after the contact and its
            # company in the CRM, not as heard.
            extraction_data = without_rep_as_contact(extraction_data, (profile or {}).get("full_name"))
            extraction_data = with_crm_identity(extraction_data, await identity_task)

        t_finish = time.perf_counter()
        stored_extraction = dict(extraction_data)
        if call_reading:
            # C04 reuses it instead of reading the same call a second time.
            stored_extraction["call_reading"] = call_reading
        # The reading also said which playbook the call was. Pinned before the memo is ready and
        # before the hooks: the island and the memo page read it at once, and scoring uses it.
        from app.services.playbooks.type_classifier import apply_reading_type

        apply_reading_type(supabase, memo_id, call_reading)
        # Before the memo reads as ready: the island that is waiting for it must see a voicemail as one.
        from app.services.telephony.reading_outcome import apply_reading_outcome

        await apply_reading_outcome(supabase, memo_id, call_reading)
        update_memo_row(
            supabase,
            memo_id,
            extraction_complete_update(
                stored_extraction,
                datetime.utcnow().isoformat(),
            ),
        )
        schedule_followup(supabase, memo_id, company_id=(memo_row or {}).get("company_id"))
        from app.services.memo_extraction_hooks import run_post_extraction_hooks

        # The hooks schedule C04 on this loop, so they stay on it; the pure bookkeeping below runs
        # off it, so the island asking whether the memo is ready gets its answer meanwhile.
        run_post_extraction_hooks(
            supabase,
            memo_id=memo_id,
            extraction=extraction_data,
        )
        from app.services.intelligence.worker import record_enqueue
        await asyncio.to_thread(
            record_enqueue,
            supabase,
            {"id": memo_id, "user_id": user_id, "extraction": extraction_data},
        )
        if trigger in PREWARM_TRIGGERS:
            # The review is opened within seconds: have its preview ready by then.
            schedule_preview_prewarm(supabase, memo_id, user_id)
        # Saving the memo, its hooks and the follow-up: the time between extraction and "ready".
        stages.append(record_stage("finish", t_finish))
        await asyncio.to_thread(
            persist_pipeline_meta,
            supabase,
            memo_id,
            stages,
            run=run_record(run_id, trigger, started_at, started_perf, outcome) if owned and run_id else None,
        )
        logger.info(
            "✅ Extract memo async complete",
            extra=log_domain(DOMAIN_MEMO, "extract_async_complete", memo_id=memo_id),
        )
        from app.services.hubspot.auto_sync import maybe_auto_approve_hubspot_call

        await maybe_auto_approve_hubspot_call(supabase, memo_id, user_id)
        
    except Exception as e:
        outcome = "failed"
        logger.exception(
            "❌ Extract memo async failed",
            extra=log_domain(DOMAIN_MEMO, "extract_async_failed", memo_id=memo_id, error=str(e)),
        )
        update_memo_row(supabase, memo_id, {
            "status": "failed",
            "error_message": str(e),
            "processing_started_at": None,
        })
        persist_pipeline_meta(
            supabase,
            memo_id,
            stages,
            run=run_record(run_id, trigger, started_at, started_perf, outcome) if owned and run_id else None,
        )
        if not owned:
            raise
    finally:
        if owned:
            await asyncio.to_thread(release_pipeline_run, supabase, memo_id, run_id)


async def start_extraction_from_transcript(
    memo_id: str,
    user_id: str,
    transcript: str,
    supabase: Client,
    *,
    field_specs: Optional[list[dict]] = None,
    source_type: str = "voice_memo",
    transcript_confidence: Optional[float] = None,
    extra_update: Optional[dict] = None,
    run_id: Optional[str] = None,
    call_date: Optional[str] = None,
    trigger: str = "extract",
    user_notes: Optional[str] = None,
) -> None:
    """
    Persist transcript and kick off background CRM field extraction.
    Shared by upload, batch STT, HubSpot call, and Speechmatics webhook paths.
    """
    from app.services.pipeline_lease import update_memo_row

    if field_specs is None:
        field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)

    update_payload = {
        "status": "extracting",
        "transcript": transcript,
        "processing_started_at": datetime.utcnow().isoformat(),
    }
    if extra_update:
        update_payload.update(extra_update)
    if transcript_confidence is not None:
        update_payload["transcript_confidence"] = transcript_confidence

    update_memo_row(supabase, memo_id, update_payload)

    extraction_service = ExtractionService()
    extract_coro = extract_memo_async(
        str(memo_id),
        user_id,
        transcript,
        supabase,
        extraction_service,
        field_specs,
        source_type=source_type,
        run_id=run_id,
        trigger=trigger,
        call_date=call_date,
        user_notes=user_notes,
    )
    if run_id:
        await extract_coro
    else:
        asyncio.create_task(extract_coro)


async def process_memo_async(
    memo_id: str,
    user_id: str,
    audio_bytes: bytes,
    content_type: str,
    supabase: Client,
):
    """
    Background task to process memo: transcribe (Deepgram Nova-3) → update status.
    No audio storage - transcribe directly from in-memory bytes.
    """
    from datetime import datetime
    from app.services.pipeline_lease import (
        acquire_pipeline_run,
        release_pipeline_run,
        run_record,
        update_memo_row,
    )
    from app.services.pipeline_meta import persist_pipeline_meta, pipeline_run
    from app.services.stt_batch import transcribe_audio
    from app.services.transcript_sanitize import raw_speaker_count, sanitize_user_transcript

    stages: list = []
    run_id = acquire_pipeline_run(supabase, memo_id, "upload")
    if not run_id:
        logger.info(
            "Process memo skipped — lease held",
            extra=log_domain(DOMAIN_MEMO, "process_lease_held", memo_id=memo_id),
        )
        return
    t0 = time.perf_counter()
    started_at = datetime.utcnow().isoformat()
    try:
        logger.info(
            "🚀 Process memo async started (batch STT)",
            extra=log_domain(DOMAIN_MEMO, "process_async_started", memo_id=memo_id, user_id=user_id),
        )
        update_memo_row(supabase, memo_id, {
            "status": "transcribing",
            "processing_started_at": datetime.utcnow().isoformat(),
        })

        with pipeline_run(run_id=run_id, trigger="upload") as stages:
            stt = await transcribe_audio(
                audio_bytes,
                content_type=content_type,
                user_id=user_id,
                diarization=True,
            )
            transcript_raw = stt.text
            transcript_text = await sanitize_user_transcript(
                transcript_raw, user_id, supabase
            )
        record_transcription_duration(time.perf_counter() - t0, "upload")
        persist_pipeline_meta(supabase, memo_id, stages)

        field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)
        await start_extraction_from_transcript(
            memo_id,
            user_id,
            transcript_text,
            supabase,
            field_specs=field_specs,
            source_type="voice_memo",
            run_id=run_id,
            trigger="upload",
            transcript_confidence=stt.confidence,
            extra_update={
                "transcript_raw": transcript_raw,
                "transcript_stt_meta": {
                    "provider": "deepgram",
                    "model": "nova-3",
                    "raw_speaker_count": raw_speaker_count(transcript_raw),
                    "diarized": True,
                },
            },
        )
        persist_pipeline_meta(
            supabase,
            memo_id,
            [],
            run=run_record(run_id, "upload", started_at, t0, "ok"),
        )
        logger.info(
            "✅ Process memo async complete (extraction started)",
            extra=log_domain(DOMAIN_MEMO, "process_async_complete", memo_id=memo_id),
        )
        
    except Exception as e:
        logger.exception(
            "❌ Process memo async failed",
            extra=log_domain(DOMAIN_MEMO, "process_async_failed", memo_id=memo_id, error=str(e)),
        )
        update_memo_row(supabase, memo_id, {
            "status": "failed",
            "error_message": str(e),
            "processing_started_at": None,
        })
        persist_pipeline_meta(
            supabase,
            memo_id,
            stages,
            run=run_record(run_id, "upload", started_at, t0, "failed"),
        )
    finally:
        release_pipeline_run(supabase, memo_id, run_id)


def _stored_interaction_kind(interaction_kind: Optional[str]) -> dict:
    """{"interaction_kind": kind} for a known kind, {} when absent (the channel is derived as
    before); 422 for an unknown one."""
    kind = (interaction_kind or "").strip()
    if kind and kind not in INTERACTION_KINDS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown interaction kind",
        )
    return {"interaction_kind": kind} if kind else {}


@router.post("/upload", response_model=UploadResponse)
async def upload_memo(
    audio: UploadFile = File(...),
    transcript: Optional[str] = Form(None),
    interaction_kind: Optional[str] = Form(None),
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Upload audio and/or transcript. No audio storage - transcript only.

    Optional interaction_kind (call, meeting, visit, voice_note) is stored on the memo;
    absent, the channel is derived as before.
    
    Flow:
    - If transcript provided: Create memo with transcript, go directly to extraction (no storage)
    - If no transcript: Transcribe from bytes in memory → Extract (no storage)
    """
    stored_kind = _stored_interaction_kind(interaction_kind)

    # Read audio bytes (needed for transcription when no transcript)
    audio_bytes = await audio.read()
    
    # Validate file size (10MB max) when we have audio
    max_size = 10 * 1024 * 1024
    if len(audio_bytes) > max_size:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File too large. Maximum size is {max_size / 1024 / 1024}MB"
        )
    
    field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)

    if transcript and transcript.strip():
        logger.info(
            "📤 Upload memo with transcript",
            extra=log_domain(DOMAIN_MEMO, "upload", user_id=user_id, has_transcript=True),
        )
        from app.services.transcript_sanitize import raw_speaker_count, sanitize_user_transcript

        transcript_raw = transcript.strip()
        transcript = await sanitize_user_transcript(transcript_raw, user_id, supabase)
        estimated_duration = len(transcript) / 15  # rough: ~15 chars/sec speech
        created = insert_memo_row(supabase, pin_playbook=True, payload={
            "user_id": user_id,
            "audio_url": "",
            "audio_duration": estimated_duration,
            "status": "extracting",
            "transcript": transcript,
            "processing_started_at": datetime.utcnow().isoformat(),
            "source_type": "voice_memo",
            **stored_kind,
        })
        
        memo_id = created["id"]
        await start_extraction_from_transcript(
            str(memo_id),
            user_id,
            transcript,
            supabase,
            field_specs=field_specs,
            source_type="voice_memo",
            extra_update={
                "transcript_raw": transcript_raw,
                "transcript_stt_meta": {
                    "provider": "upload",
                    "raw_speaker_count": raw_speaker_count(transcript_raw),
                },
            },
        )
        logger.info(
            "✅ Upload memo created (transcript) - extraction started",
            extra=log_domain(DOMAIN_MEMO, "upload_complete", memo_id=memo_id, user_id=user_id),
        )
        return UploadResponse(
            id=str(memo_id),
            status="extracting",
            statusUrl=f"/api/v1/memos/{memo_id}"
        )
    else:
        # No transcript - transcribe from bytes via Speechmatics batch
        from app.config import settings
        if not settings.SPEECHMATICS_API_KEY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Transcript required. Speechmatics is disabled. Use recording with real-time transcription (Speechmatics) or provide transcript."
            )
        if not audio.content_type or not audio.content_type.startswith("audio/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File must be an audio file when transcript is not provided"
            )
        
        logger.info(
            "📤 Upload memo with audio",
            extra=log_domain(DOMAIN_MEMO, "upload", user_id=user_id, has_transcript=False, audio_len=len(audio_bytes)),
        )
        estimated_duration = len(audio_bytes) / (1024 * 1024) * 60
        created = insert_memo_row(supabase, pin_playbook=True, payload={
            "user_id": user_id,
            "audio_url": "",
            "audio_duration": estimated_duration,
            "status": "uploading",
            "source_type": "voice_memo",
            **stored_kind,
        })
        
        memo_id = created["id"]
        logger.info(
            "✅ Upload memo created (audio)",
            extra=log_domain(DOMAIN_MEMO, "upload_complete", memo_id=memo_id, user_id=user_id),
        )
        
        asyncio.create_task(
            process_memo_async(
                memo_id,
                user_id,
                audio_bytes,
                audio.content_type or "audio/webm",
                supabase,
            )
        )
        
        return UploadResponse(
            id=str(memo_id),
            status="uploading",
            statusUrl=f"/api/v1/memos/{memo_id}"
        )


def _pin_picked_type(supabase: Client, memo: dict, key: str, source: str = "rep") -> None:
    """Pins the type the call had when it ended. `source` says who chose it: the rep's pick is
    theirs (`manual`, nothing re-types it); Vocify's suggestion is `live`, so the call reading can
    still correct it. A type the memo cannot have is ignored (the memo keeps the pin it was born
    with): without a live playbook, or with TYPE_BY_CHANNEL_ENABLED not a type of the memo's channel.
    Never raises."""
    from app.services.playbooks import channel_types
    from app.services.playbooks.catalog import INTERNAL_KEY
    from app.services.playbooks.live import live_version_id
    from app.services.playbooks.routing import merge_pin_meta

    pin_source = "manual" if source == "rep" else channel_types.LIVE_SOURCE
    extra = {"picked": "during_call"} if pin_source == "manual" else {}
    company_id = str(memo.get("company_id") or "")
    try:
        if channel_types.enabled(supabase, company_id):
            if pin_source != "manual" and channel_types.pin_source(memo.get("pipeline_meta")) in channel_types.FINAL_SOURCES:
                return  # Vocify's live guess never replaces a CRM decision made at capture.
            if key != INTERNAL_KEY:
                types = channel_types._types(company_id)
                if key not in channel_types.candidates(types, interaction_kind_of(memo)):
                    return
            update = channel_types.pin_fields(supabase, company_id, key, pin_source, memo.get("pipeline_meta"), **extra)
        else:
            version = None
            if key != INTERNAL_KEY:
                version = live_version_id(supabase, company_id, key)
                if not version:
                    return
            update = {
                "sales_motion_key": key,
                "playbook_version_id": str(version) if version else None,
                "pipeline_meta": merge_pin_meta(memo.get("pipeline_meta"), pin_source, **extra),
            }
        supabase.table("memos").update(update).eq("id", str(memo["id"])).execute()
    except Exception:
        logger.warning("could not pin the type the call ended with", exc_info=True)


class UploadTranscriptRequest(BaseModel):
    """Transcript-only upload (from real-time transcription or meeting transcript paste)"""
    transcript: str
    source_type: Optional[str] = None  # 'voice_memo' | 'meeting_transcript', default voice_memo
    interaction_kind: Optional[str] = None  # call | meeting | visit | voice_note; absent = derived
    # True when speakers come from separate audio channels (desktop: mic = rep, meeting audio = others).
    speakers_verified: bool = False
    # What the rep typed during the meeting; steers the summary.
    notes: Optional[str] = None
    # The CRM contact the call was with, known live from the record on screen (desktop).
    hubspot_contact_id: Optional[str] = Field(default=None, pattern=r"^\d{1,32}$")
    # The deal or company open on screen when the call was recorded (desktop): the call is saved there.
    hubspot_deal_id: Optional[str] = Field(default=None, pattern=r"^\d{1,32}$")
    crm_company_id: Optional[str] = Field(default=None, pattern=r"^\d{1,32}$")
    # The app the call happened in, as the desktop saw it (e.g. "Google Meet", "Zoom"): context
    # for reading the call's type.
    call_source: Optional[str] = Field(default=None, max_length=60)
    # What kind of app that is ("unknown": the desktop could not tell): only a meeting app, or none, is linked to the
    # calendar meeting going on. Absent: linked as before.
    call_source_kind: Optional[Literal["call", "meeting", "unknown"]] = None
    # The call's type when it ended, and who chose it: "rep" (theirs, nothing re-types it) or
    # "vocify" (a live suggestion the call reading may still correct). Absent = "rep", as before.
    sales_motion_key: Optional[str] = Field(default=None, max_length=64)
    type_source: Literal["rep", "vocify"] = "rep"
    # Who the meeting app showed speaking on the other side (desktop reads Zoom's screen).
    participants: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=20)
    # A Vocify call placed from the desktop: its live transcript becomes the call's memo at hang-up,
    # instead of waiting for Twilio's recording (which is still attached to the same memo later).
    call_sid: Optional[str] = Field(default=None, pattern=r"^CA[0-9a-f]{32}$")
    call_duration_seconds: Optional[float] = Field(default=None, ge=0, le=6 * 3600)
    # When the desktop recording began: links it to the calendar meeting it belongs to.
    recording_started_at: Optional[datetime] = None
    # The desktop recording's id, the same one its live session sent: the server kept that call's audio, and the memo
    # is written from the whole call transcribed at once (desktop_recording.py), not from the live pieces.
    capture_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9-]{8,64}$")


def _link_calendar_meeting(
    supabase: Client,
    user_id: str,
    payload: dict,
    started_at: datetime,
    call_source: str,
    speaker_names: list[str],
) -> None:
    """The calendar meeting a desktop recording belongs to gives the memo its attendees (with
    emails and HubSpot contacts) and, when the CRM tab on screen gave none, the one outside
    contact it was with. Never blocks the memo."""
    from app.services.meetings import calendar_events

    try:
        started = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
        rows = calendar_events.rows_for_user(
            supabase, user_id, started - calendar_events.LOOK_BACK, started + calendar_events.LINK_WINDOW
        )
        meeting = calendar_events.for_recording(rows, started, call_source)
        if not meeting:
            return
        payload["attendees"] = calendar_events.memo_attendees(meeting, speaker_names)
        contact = calendar_events.single_contact(meeting)
        if contact and not payload.get("hubspot_contact_id"):
            payload["hubspot_contact_id"] = contact
        payload["pipeline_meta"] = {
            **(payload.get("pipeline_meta") or {}),
            "calendar_event": {"id": meeting["recall_event_id"], "title": meeting.get("title")},
        }
    except Exception:
        logger.warning("Linking the recording to its calendar meeting failed", exc_info=True)


@router.post("/upload-transcript", response_model=UploadResponse)
async def upload_transcript_only(
    body: UploadTranscriptRequest,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Create memo from transcript only (no audio).
    Use when real-time transcription (Speechmatics/Deepgram) already produced the transcript.
    """
    transcript = (body.transcript or "").strip()
    if not transcript:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transcript is required",
        )
    stored_kind = _stored_interaction_kind(body.interaction_kind)
    from app.services.transcript_sanitize import raw_speaker_count, sanitize_user_transcript

    transcript_raw = transcript
    transcript = await sanitize_user_transcript(transcript_raw, user_id, supabase)
    source_type = body.source_type or "voice_memo"
    if source_type not in ("voice_memo", "meeting_transcript"):
        source_type = "voice_memo"

    field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)
    stt_meta = {
        "provider": "upload",
        "raw_speaker_count": raw_speaker_count(transcript_raw),
    }

    estimated_duration = len(transcript) / 15
    created = insert_memo_row(supabase, pin_playbook=True, payload={
        "user_id": user_id,
        "audio_url": "",
        "audio_duration": estimated_duration,
        "status": "extracting",
        "transcript": transcript,
        "source_type": source_type,
        "processing_started_at": datetime.utcnow().isoformat(),
        **stored_kind,
    })
    
    memo_id = created["id"]
    await start_extraction_from_transcript(
        str(memo_id),
        user_id,
        transcript,
        supabase,
        field_specs=field_specs,
        source_type=source_type,
        extra_update={"transcript_raw": transcript_raw, "transcript_stt_meta": stt_meta},
    )
    
    return UploadResponse(
        id=str(memo_id),
        status="extracting",
        statusUrl=f"/api/v1/memos/{memo_id}"
    )


from app.services.telephony.call_memo_claim import claim_call_memo, find_user_call  # noqa: E402
from app.services.telephony.call_processor import finalize_screened_out_memo  # noqa: E402
from app.services.telephony.call_screening import classify_call_outcome  # noqa: E402


@router.post("/upload-and-extract", response_model=UploadResponse)
async def upload_transcript_and_extract(
    body: UploadTranscriptRequest,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Create memo from transcript and start AI extraction in one call.
    Use when the user has already reviewed the transcript (e.g. RecordPage "Accept & Continue").
    Returns immediately with status "extracting"; extraction runs in background.
    With `call_sid` (a Vocify call from the desktop) the memo is that call's memo, unless
    Twilio's recording already made it; either way the call ends up with one memo.
    """
    transcript = (body.transcript or "").strip()
    if not transcript:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transcript is required",
        )
    call_row = None
    if body.call_sid:
        call_row = find_user_call(supabase, user_id, body.call_sid)
        if not call_row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
        if call_row.get("memo_id"):
            # Twilio's recording got there first: that memo is the call's.
            existing = str(call_row["memo_id"])
            return UploadResponse(id=existing, status="extracting", statusUrl=f"/api/v1/memos/{existing}")
    stored_kind = _stored_interaction_kind(body.interaction_kind)
    from app.services.transcript_sanitize import raw_speaker_count, sanitize_transcript_now

    transcript_raw = transcript
    # The transcript's repair (blocking reads + CPU) runs off the event loop while the CRM's fields load.
    transcript, field_specs = await asyncio.gather(
        asyncio.to_thread(sanitize_transcript_now, transcript_raw, user_id, supabase, speakers_verified=body.speakers_verified),
        _curated_field_specs_for_primary_crm(supabase, user_id),
    )
    stt_meta = {
        "provider": "upload",
        "raw_speaker_count": raw_speaker_count(transcript_raw),
    }
    if body.speakers_verified:
        stt_meta["speakers"] = "channels"

    source_type = body.source_type or "voice_memo"
    if source_type not in ("voice_memo", "meeting_transcript"):
        source_type = "voice_memo"

    estimated_duration = len(transcript) / 15
    payload = {
        "user_id": user_id,
        "audio_url": "",
        "audio_duration": estimated_duration,
        "status": "extracting",
        "transcript": transcript,
        "source_type": source_type,
        "processing_started_at": datetime.utcnow().isoformat(),
        **stored_kind,
    }
    if body.hubspot_contact_id:
        # Born with its contact: playbook routing, extraction and the review target use it.
        payload["hubspot_contact_id"] = body.hubspot_contact_id
    if body.hubspot_deal_id:
        payload["hubspot_deal_id"] = body.hubspot_deal_id
    meta: dict = {}
    call_source = (body.call_source or "").strip()
    if call_source:
        meta["call_source"] = call_source
    if body.crm_company_id:
        meta["crm_company_id"] = body.crm_company_id
    if meta:
        payload["pipeline_meta"] = meta
    user_notes = (body.notes or "").strip()[:USER_NOTES_MAX_CHARS] or None
    if user_notes:
        # Only written when present, so memos without notes never depend on migration 073.
        payload["user_notes"] = user_notes
    participants = [name.strip() for name in body.participants if name.strip()]
    if participants:
        payload["attendees"] = [{"name": name, "email": None} for name in participants]
    from app.services.meetings.calendar_events import may_be_calendar_meeting

    if not call_row and body.recording_started_at and may_be_calendar_meeting(call_source, body.call_source_kind):
        _link_calendar_meeting(supabase, user_id, payload, body.recording_started_at, call_source, participants)
    if call_row:
        # The same memo a Vocify call gets from its recording, born from the live transcript.
        payload["source"] = "vocify_call"
        payload["audio_duration"] = float(body.call_duration_seconds or estimated_duration)
        if call_row.get("hubspot_contact_id"):
            payload["hubspot_contact_id"] = call_row["hubspot_contact_id"]
        if call_row.get("hubspot_deal_id"):
            payload["hubspot_deal_id"] = call_row["hubspot_deal_id"]
        if call_row.get("recording_path"):
            payload["recording_path"] = call_row["recording_path"]
    created = insert_memo_row(supabase, pin_playbook=True, payload=payload)

    memo_id = created["id"]
    if call_row:
        winner = claim_call_memo(supabase, body.call_sid, str(memo_id))
        if winner and winner != str(memo_id):
            return UploadResponse(id=winner, status="extracting", statusUrl=f"/api/v1/memos/{winner}")
        duration = float(body.call_duration_seconds or estimated_duration)
        outcome = classify_call_outcome(transcript, duration)
        supabase.table("outbound_calls").update({"call_disposition": outcome}).eq(
            "carrier_call_id", body.call_sid
        ).execute()
        if outcome != "connected":
            # Voicemail or nobody there: kept with its transcript, nothing to extract (as from the recording).
            await finalize_screened_out_memo(supabase, str(memo_id), transcript, duration, outcome, body.call_sid)
            return UploadResponse(
                id=str(memo_id),
                status="pending_review",
                statusUrl=f"/api/v1/memos/{memo_id}",
                screeningOutcome=outcome,
            )
        source_type = "vocify_call"
        stt_meta["screening_outcome"] = outcome
    if body.sales_motion_key:
        _pin_picked_type(supabase, created, body.sales_motion_key.strip(), body.type_source)

    await start_extraction_from_transcript(
        str(memo_id),
        user_id,
        transcript,
        supabase,
        field_specs=field_specs,
        source_type=source_type,
        extra_update={"transcript_raw": transcript_raw, "transcript_stt_meta": stt_meta},
        user_notes=user_notes,
    )
    if body.capture_id and body.speakers_verified and not call_row:
        # A desktop call: its note is written from the live transcript above, at once. The live service's
        # recording is only attached for playback once it is stored; it is not transcribed a second time.
        from app.services.desktop_recording import attach_recording

        asyncio.create_task(
            attach_recording(supabase, str(memo_id), user_id=user_id, capture_id=body.capture_id, sent_at_ms=int(time.time() * 1000))
        )

    return UploadResponse(
        id=str(memo_id),
        status="extracting",
        statusUrl=f"/api/v1/memos/{memo_id}"
    )


@router.get("", response_model=list[Memo])
async def list_memos(
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
    limit: int = 20,
    offset: int = 0,
    hubspot_deal_id: Optional[str] = None,
    hubspot_contact_id: Optional[str] = None,
    scope: str = Query("me"),
    author_user_id: Optional[str] = None,
    memo_status: Optional[str] = Query(None, alias="status"),
    reached_only: bool = False,
    interaction_kind: Optional[str] = Query(None),
    sales_motion_key: Optional[str] = Query(None),
    search: Optional[str] = Query(None, max_length=100),
):
    """
    List memos.

    Members see their own. Owners and admins may pass scope=company to see
    every teammate, optionally filtered by author_user_id.

    Optional HubSpot filters (for the extension on a deal/contact page):
    - hubspot_deal_id: memos from calls on that deal, or approved against it
    - hubspot_contact_id: memos from calls on that contact

    scope=handoffs (T4/D8): the SDR's memos for one handed-off contact, for the AE it
    was handed to. Requires hubspot_contact_id; with no active-or-closed handoff for
    that contact and this viewer (or HANDOFF_ENABLED off), it returns an empty list
    rather than an error - there is simply nothing to show yet.

    Optional status: exact pipeline status (e.g. pending_review). Screened-out
    calls (voicemail, no answer) are pending_review too; reached_only=true
    drops them and keeps memos with no screening outcome.

    Optional interaction_kind (call, meeting, visit, voice_note) and sales_motion_key (the
    memo's type): rows from before interaction_kind was stamped are matched by their origin.

    Optional search: part of the contact's name, any case (the name the extraction read from the call).
    """
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    status_value = (memo_status if isinstance(memo_status, str) else "").strip() or None
    if status_value and status_value not in MEMO_PIPELINE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown memo status",
        )
    kind_value = (interaction_kind if isinstance(interaction_kind, str) else "").strip() or None
    if kind_value and kind_value not in INTERACTION_KINDS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown interaction kind",
        )
    motion_value = (sales_motion_key if isinstance(sales_motion_key, str) else "").strip() or None
    membership, members, authors = load_viewer_scope(supabase, user_id)
    role = membership.role if membership else None
    visibility = effective_visibility(supabase, membership)
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_norm = str(scope_value or "me").strip().lower()
    if scope_norm == "company" and not can_view_company_activity(role, visibility):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can list company activity",
        )
    if scope_norm == "handoffs":
        contact_filter = (hubspot_contact_id or "").strip() or None
        sdr_ids = sorted(_active_handoff_sdr_ids_for_contact(
            supabase,
            membership=membership,
            members=members,
            contact_id=contact_filter,
            viewer_id=user_id,
        ))
        if not sdr_ids:
            return []
        query = (
            supabase.table("memos")
            .select("*")
            .eq("hubspot_contact_id", contact_filter)
            .order("created_at", desc=True)
            .limit(limit)
            .offset(offset)
        )
        query = query.eq("user_id", sdr_ids[0]) if len(sdr_ids) == 1 else query.in_("user_id", sdr_ids)
        return [
            _memo_from_row(memo_data, authors.get(str(memo_data.get("user_id"))))
            for memo_data in (query.execute().data or [])
        ]
    try:
        user_ids = resolve_list_user_ids(
            viewer_id=user_id,
            viewer_role=role,
            member_ids=company_user_ids(members),
            scope=scope_norm,
            author_user_id=(author_user_id or "").strip() or None,
            viewer_visibility=visibility,
        )
    except UnknownCompanyAuthor:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Author is not in your company",
        )

    q = (
        supabase.table("memos")
        .select("*")
        .order("created_at", desc=True)
        .limit(limit)
        .offset(offset)
    )
    if len(user_ids) == 1:
        q = q.eq("user_id", user_ids[0])
    else:
        q = q.in_("user_id", user_ids)

    deal_id = (hubspot_deal_id or "").strip() or None
    contact_id = (hubspot_contact_id or "").strip() or None

    if deal_id:
        # Call memos linked at ingest + memos later matched/approved to this deal
        q = q.or_(f"hubspot_deal_id.eq.{deal_id},matched_deal_id.eq.{deal_id}")
    elif contact_id:
        q = q.eq("hubspot_contact_id", contact_id)
    if status_value:
        q = q.eq("status", status_value)
    if kind_value:
        q = q.or_(interaction_kind_filter(kind_value))
    if motion_value:
        q = q.eq("sales_motion_key", motion_value)
    search_value = (search if isinstance(search, str) else "").strip()
    if search_value:
        literal = search_value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        q = q.ilike("extraction->>contactName", f"%{literal}%")
    if reached_only is True:
        # Repeated `or` params are ANDed by PostgREST, so this composes with the deal filter.
        unreached = ",".join(sorted(SKIPPED_SCREENING))
        q = q.or_(f"screening_outcome.is.null,screening_outcome.not.in.({unreached})")

    result = q.execute()
    memos = []
    for memo_data in result.data or []:
        try:
            memos.append(_memo_from_row(memo_data, authors.get(str(memo_data.get("user_id")))))
        except HTTPException:
            # One unreadable row (already logged with its id) must not empty the whole list.
            continue
    return memos


class UsageDay(BaseModel):
    date: str  # YYYY-MM-DD (UTC)
    interactions: int


class UsageActivity(BaseModel):
    action: str
    company: str
    time: str
    type: str  # "memo" | "sync"


class UsageResponse(BaseModel):
    period_start: str  # the first day of this month (UTC): every "this month" number counts from here
    calls: int
    meetings: int
    recorded_minutes: int
    crm_updates: int
    dialer_minutes: int  # minutes of calls made from Vocify's own dialer
    total_interactions: int  # all time
    daily: List[UsageDay]  # the last 30 days, oldest first
    recent_activity: List[UsageActivity]


USAGE_DAYS = 30
_USAGE_PAGE = 1000


def _all_rows(query_for_page) -> list[dict]:
    """Every row of a query, a page at a time (PostgREST answers at most a page per request)."""
    rows: list[dict] = []
    while True:
        page = query_for_page(len(rows), len(rows) + _USAGE_PAGE - 1).execute().data or []
        rows += page
        if len(page) < _USAGE_PAGE:
            return rows


def _day(value: object) -> Optional[str]:
    return str(value)[:10] if value else None


@router.get("/usage", response_model=UsageResponse)
async def get_usage(
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """The signed-in rep's own usage: this month's calls, meetings, recorded time, CRM updates and dialer minutes,
    the last 30 days day by day, and the latest activity."""
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    since = min(month_start, (now - timedelta(days=USAGE_DAYS - 1)).replace(hour=0, minute=0, second=0, microsecond=0))

    def memos_page(lo: int, hi: int):
        return (
            supabase.table("memos")
            .select("created_at,audio_duration,interaction_kind")
            .eq("user_id", user_id)
            .gte("created_at", since.isoformat())
            .order("created_at")
            .range(lo, hi)
        )

    def dialed_page(lo: int, hi: int):
        return (
            supabase.table("outbound_calls")
            .select("recording_duration")
            .eq("user_id", user_id)
            .gte("created_at", month_start.isoformat())
            .order("created_at")
            .range(lo, hi)
        )

    rows, dialed = await asyncio.gather(asyncio.to_thread(_all_rows, memos_page), asyncio.to_thread(_all_rows, dialed_page))
    total, approved = await asyncio.gather(
        asyncio.to_thread(lambda: supabase.table("memos").select("id", count="exact").eq("user_id", user_id).limit(1).execute().count or 0),
        asyncio.to_thread(
            lambda: supabase.table("memos")
            .select("id", count="exact")
            .eq("user_id", user_id)
            .eq("status", "approved")
            .gte("approved_at", month_start.isoformat())
            .limit(1)
            .execute()
            .count
            or 0
        ),
    )
    recent_rows = await asyncio.to_thread(
        lambda: supabase.table("memos")
        .select("status,created_at,extraction->>companyName,extraction->>contactName")
        .eq("user_id", user_id)
        .order("created_at", desc=True)
        .limit(10)
        .execute()
        .data
        or []
    )

    month_day = month_start.date().isoformat()
    month = [r for r in rows if (_day(r.get("created_at")) or "") >= month_day]
    seconds = sum(float(r.get("audio_duration") or 0) for r in month)
    dialer_seconds = sum(float(r.get("recording_duration") or 0) for r in dialed)

    per_day: dict[str, int] = {}
    for r in rows:
        day = _day(r.get("created_at"))
        if day:
            per_day[day] = per_day.get(day, 0) + 1
    first = now.date() - timedelta(days=USAGE_DAYS - 1)
    daily = [
        UsageDay(date=(first + timedelta(days=i)).isoformat(), interactions=per_day.get((first + timedelta(days=i)).isoformat(), 0))
        for i in range(USAGE_DAYS)
    ]

    recent = [
        UsageActivity(
            action="Synced to CRM" if r.get("status") == "approved" else "Created memo",
            company=(r.get("companyName") or r.get("contactName") or "").strip(),
            time=r.get("created_at") or "",
            type="sync" if r.get("status") == "approved" else "memo",
        )
        for r in recent_rows
    ]

    return UsageResponse(
        period_start=month_start.date().isoformat(),
        calls=sum(1 for r in month if r.get("interaction_kind") != "meeting"),
        meetings=sum(1 for r in month if r.get("interaction_kind") == "meeting"),
        recorded_minutes=round(seconds / 60),
        crm_updates=approved,
        dialer_minutes=round(dialer_seconds / 60),
        total_interactions=total,
        daily=daily,
        recent_activity=recent,
    )


@router.get("/{memo_id}", response_model=Memo)
def get_memo(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """Get a single memo by ID"""
    memo_data, authors = _require_viewable_memo(supabase, str(memo_id), user_id)
    owner_id = str(memo_data.get("user_id") or "")
    return _memo_from_row(memo_data, authors.get(owner_id), supabase=supabase)


# Maps SyncResult.error_code (set in sync.py / salesforce_provider.py) to an HTTP
# status for the /approve endpoint. Only codes that represent a predictable,
# user-actionable business failure get a 4xx here - anything else (API_ERROR,
# UNKNOWN_ERROR, SF_SYNC_FAILED, or an unrecognized code) defaults to 500,
# matching prior behavior for those genuinely opaque/operational failures.
_CRM_SYNC_ERROR_STATUS: dict[Optional[str], int] = {
    # Request was well-formed, but the current CRM connection can't satisfy it
    # (Salesforce requires an Opportunity; the caller asked to skip it). This is
    # a conflict between the request's intent and the connection's capabilities,
    # not a malformed body - 422 is reserved for that (FastAPI emits it itself
    # for pydantic validation errors), so 409 is the accurate fit here.
    "SKIP_DEAL_UNSUPPORTED": status.HTTP_409_CONFLICT,
    # Same class of conflict as SKIP_DEAL_UNSUPPORTED above: the rep marked a
    # call outcome, but the connected CRM (Salesforce, for now) has no
    # implementation for it yet - see salesforce_provider.py.
    "CALL_OUTCOME_UNSUPPORTED": status.HTTP_409_CONFLICT,
    # The CRM connection's token is invalid or lacks a required scope. Same
    # class of problem as "you need to reconnect" - 401 signals that directly
    # instead of a misleading 500.
    "AUTH_ERROR": status.HTTP_401_UNAUTHORIZED,
    "SCOPE_ERROR": status.HTTP_401_UNAUTHORIZED,
}


@router.post("/{memo_id}/approve", response_model=Union[Memo, SyncResult])
async def approve_memo(
    memo_id: UUID,
    payload: Optional[ApproveMemoRequest] = None,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Approve a memo and push to CRM
    
    If extraction is provided in payload, it will be used instead of the stored extraction.
    This allows users to edit the extraction before approving.
    
    Idempotency: If memo is already approved and extraction hasn't changed, returns existing result.
    
    When HubSpot integration is implemented, this will:
    1. Get user's CRM connection
    2. Map extraction to CRM fields
    3. Push to CRM (create/update deal, contact, etc.)
    4. Create CRM update records for audit trail
    """
    memo_data = _require_readable_memo(supabase, str(memo_id), user_id)

    # Use provided extraction (if edited) or stored extraction
    if payload and payload.extraction:
        extraction_data = payload.extraction.model_dump()
    else:
        extraction_data = memo_data.get("extraction")
    
    if not extraction_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No extraction data available. Please wait for processing to complete."
        )
    
    # Lista 4 T4 (AFTER_CALL_FLOW_ENABLED): the rep's after-call outcome rides on the approval.
    # Only the rep who made the call records it (a manager approving a teammate's memo syncs
    # the fields, not an outcome - no handoff in someone else's name).
    after_call_on = bool(
        payload is not None
        and payload.rep_outcome
        and str(memo_data.get("user_id") or "") == str(user_id)
        and after_call_api.enabled(supabase, memo_data.get("company_id"))
    )

    # Idempotency check: If already approved and extraction hasn't changed, return existing
    if memo_data.get("status") == "approved" and memo_data.get("approved_at"):
        # Check if extraction was edited (re-approval with changes)
        if payload and payload.extraction:
            # Extraction was edited, allow re-approval
            pass
        else:
            # Same extraction, already approved - return existing memo (idempotent). Lista 4
            # T4: an outcome sent here (auto-approve landed while the rep was in the panel)
            # is still recorded, the same way POST /memos/{id}/outcome records it.
            outcome_hint = None
            if after_call_on and payload is not None:
                outcome_hint = await after_call_api.apply_outcome_to_approved(
                    supabase,
                    memo=memo_data,
                    membership=after_call_api._membership_or_none(supabase, user_id),
                    user_id=user_id,
                    body=RecordOutcomeRequest(
                        rep_outcome=payload.rep_outcome,
                        followup_at=payload.followup_at,
                        disqualify_reason=payload.disqualify_reason or payload.lost_reason,
                        lead_status=payload.lead_status,
                    ),
                )
            return Memo(
                id=memo_data["id"],
                userId=memo_data["user_id"],
                audioUrl=memo_data.get("audio_url") or "",
                audioDuration=memo_data["audio_duration"],
                status=memo_data["status"],
                transcript=memo_data.get("transcript"),
                transcriptConfidence=memo_data.get("transcript_confidence"),
                extraction=memo_data.get("extraction"),
                errorMessage=memo_data.get("error_message"),
                createdAt=memo_data["created_at"],
                processedAt=memo_data.get("processed_at"),
                approvedAt=memo_data.get("approved_at"),
                after_call=outcome_hint,
            )
    
    try:
        result = await approve_memo_core(supabase, str(memo_id), user_id, payload)
        if after_call_on and payload is not None:
            # The CRM took the call (and its outcome): now what the outcome does in Vocify.
            result.after_call = after_call_api.record_outcome_for_user(
                supabase,
                memo=memo_data,
                user_id=user_id,
                rep_outcome=payload.rep_outcome,
                followup_at=payload.followup_at,
                contact_id=getattr(result, "contact_id", None),
                deal_id=getattr(result, "deal_id", None),
            )
        return result
    except CRMSyncError as e:
        # A predictable business failure from the CRM provider (e.g. "Salesforce
        # needs a deal") is not a server bug: a 500 hides it in the same bucket as
        # real crashes and monitoring can't tell them apart. Map the SyncResult's
        # own error_code (never invented here, only forwarded) to a 4xx, and fall
        # back to 500 only for codes that are genuinely opaque/operational.
        status_code = _CRM_SYNC_ERROR_STATUS.get(e.error_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        return JSONResponse(
            status_code=status_code,
            content={"detail": str(e), "error_code": e.error_code},
        )
    except ValueError as e:
        detail = str(e)
        if "Memo not found" in detail:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail) from e
        if "No extraction" in detail:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
        if "Multiple CRMs" in detail or "primary CRM" in detail.lower():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
        if "Unsupported CRM provider" in detail:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=detail) from e
        if (
            "HubSpot authorization expired" in detail
            or "Could not refresh HubSpot" in detail
            or (
                "Authentication failed" in detail
                and (
                    "expired" in detail.lower()
                    or "oauth" in detail.lower()
                )
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=detail if "HubSpot" in detail else "HubSpot session expired. Disconnect and reconnect in Integrations.",
            ) from e
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=detail,
        ) from e


class ApproveContactRequest(BaseModel):
    # Built like the review screen builds it when the rep unticked fields; absent = as extracted.
    extraction: Optional[MemoExtraction] = None
    # The deal the island's preview landed on (the contact's only open deal): saved where it was shown.
    deal_id: Optional[str] = None
    # Where the rep left this call in the island's "Saved on" chips; None = the company's setting.
    call_targets: Optional[List[Literal["deal", "company", "contact"]]] = Field(None, min_length=1)
    # The rep ticked "+ New deal" in the island: a call without a deal gets one (the company's deal rule still applies).
    new_deal: bool = False


@router.post("/{memo_id}/approve-contact", response_model=Union[Memo, SyncResult])
async def approve_memo_for_contact(
    memo_id: UUID,
    body: Optional[ApproveContactRequest] = None,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    One-click approve from the Mac app right after a call: exactly what auto-approve sends
    (the memo's own contact and its matched deal, no new company, the extraction as is).
    A call with no contact is saved on its deal (or the company open on screen) when it has one:
    a Pipedrive deal linked only to an organization has no person (Movertis' cold-call deals,
    2026-11-19), and the call is still that deal's. Anything that needs a choice (another contact,
    a new deal, edits) goes through review.
    """
    from app.services.hubspot.auto_sync import approval_payload_for_auto_sync
    from app.services.playbooks.catalog import INTERNAL_KEY

    memo_data = _require_readable_memo(supabase, str(memo_id), user_id)
    if str(memo_data.get("user_id") or "") != str(user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the rep who made the call approves from here")
    contact_id = str(memo_data.get("hubspot_contact_id") or "").strip() or None
    deal_id = (
        str(memo_data.get("hubspot_deal_id") or memo_data.get("matched_deal_id") or "").strip()
        or ((body.deal_id or "").strip() if body else "")
        or None
    )
    # The company open on screen during the call, when there was one.
    company_id = str((memo_data.get("pipeline_meta") or {}).get("crm_company_id") or "").strip() or None
    if memo_data.get("sales_motion_key") == INTERNAL_KEY:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Needs review: an internal call")
    if not (contact_id or deal_id or company_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Needs review: no contact, deal or company to update")
    if memo_data.get("status") not in ("pending_review", "approved"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Not ready to approve yet")
    payload = approval_payload_for_auto_sync(contact_id=contact_id, deal_id=deal_id)
    payload.company_id = company_id
    if body and body.call_targets:
        payload.call_targets = body.call_targets
    if body and body.new_deal and not payload.deal_id:
        payload.is_new_deal, payload.skip_deal = True, False
    if body and body.extraction:
        payload.extraction = body.extraction
    return await approve_memo(memo_id, payload, supabase, user_id)


class CrmTargetRequest(BaseModel):
    # The CRM contact the rep picked for this call.
    contact_id: Optional[str] = None
    # The deal the rep picked; null = no deal. Absent = keep the memo's (or drop it when the contact changed).
    deal_id: Optional[str] = None


@router.put("/{memo_id}/crm-target")
def set_memo_crm_target(
    memo_id: UUID,
    body: CrmTargetRequest,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """The contact (and deal) the rep picked in the review, kept on the memo before approval: a reload, the
    island's Update CRM and every later preview start from it instead of what the call first matched."""
    memo_data = _require_readable_memo(supabase, str(memo_id), user_id)
    if memo_data.get("status") == "approved":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already approved")
    update: dict = {}
    contact_id = (body.contact_id or "").strip()
    if contact_id and contact_id != str(memo_data.get("hubspot_contact_id") or ""):
        # The deal matched for the previous contact is not this contact's.
        update.update(hubspot_contact_id=contact_id, hubspot_deal_id=None, matched_deal_id=None, matched_deal_name=None)
    if "deal_id" in body.model_fields_set:
        deal_id = (body.deal_id or "").strip() or None
        if deal_id != (memo_data.get("hubspot_deal_id") or memo_data.get("matched_deal_id")):
            update.update(hubspot_deal_id=deal_id, matched_deal_id=deal_id, matched_deal_name=None)
    if update:
        supabase.table("memos").update(update).eq("id", str(memo_id)).execute()
    return {
        "contact_id": update.get("hubspot_contact_id", memo_data.get("hubspot_contact_id")),
        "deal_id": update.get("hubspot_deal_id", memo_data.get("hubspot_deal_id")),
    }


@router.get("/{memo_id}/crm-updates", response_model=List[CRMUpdate])
async def get_memo_crm_updates(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """Get all CRM updates for a memo"""
    # Verify memo belongs to user
    memo_result = supabase.table("memos").select("id").eq("id", str(memo_id)).eq("user_id", user_id).execute()
    
    if not memo_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found"
        )
    
    # Get CRM updates
    crm_updates_service = CRMUpdatesService(supabase)
    updates_data = await crm_updates_service.get_memo_updates(str(memo_id))
    
    updates = []
    for update_data in updates_data:
        updates.append(CRMUpdate(
            id=update_data["id"],
            memo_id=update_data["memo_id"],
            user_id=update_data["user_id"],
            crm_connection_id=update_data["crm_connection_id"],
            action_type=update_data["action_type"],
            resource_type=update_data["resource_type"],
            data=update_data["data"],
            status=update_data["status"],
            resource_id=update_data.get("resource_id"),
            response=update_data.get("response"),
            error_message=update_data.get("error_message"),
            retry_count=update_data.get("retry_count", 0),
            created_at=update_data["created_at"],
            completed_at=update_data.get("completed_at"),
        ))
    
    return updates


def get_hubspot_client_from_connection(
    user_id: str,
    supabase: Client,
) -> tuple[HubSpotClient, str]:
    """Get HubSpot client and connection ID from user's connection (refreshes OAuth token if needed)."""
    from app.services.hubspot.oauth import ensure_fresh_hubspot_connection

    try:
        result = supabase.table("crm_connections").select("*").eq(
            "user_id", user_id
        ).eq("provider", "hubspot").eq("status", "connected").single().execute()
        
        if not result.data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HubSpot connection not found",
            )
        
        connection = ensure_fresh_hubspot_connection(supabase, result.data)
        return HubSpotClient(connection["access_token"]), connection["id"]
    except HTTPException:
        raise
    except Exception as e:
        error_str = str(e)
        if "no rows" in error_str.lower() or "PGRST116" in error_str:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HubSpot connection not found",
            )
        raise


@router.post("/{memo_id}/match", response_model=list[DealMatch])
async def match_memo_to_deals(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Find matching HubSpot deals for a memo.
    
    Searches for existing deals based on company name, contact info,
    or deal name from the extraction.
    
    Returns top 3 matches with confidence scores.
    """
    # Get memo
    memo_result = supabase.table("memos").select("*").eq("id", str(memo_id)).eq("user_id", user_id).single().execute()
    
    if not memo_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    
    memo_data = memo_result.data
    extraction_data = memo_data.get("extraction")
    memo_status = memo_data.get("status", "unknown")
    
    if not extraction_data:
        status_hint = ""
        if memo_status in ("uploading", "transcribing", "extracting"):
            status_hint = f" Memo is still processing (status: {memo_status})."
        elif memo_status == "failed":
            status_hint = " Processing failed. Use Re-extract if you have a transcript."
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Memo extraction not available.{status_hint}",
        )
    
    try:
        provider, conn = await get_memo_crm_or_none_with_hubspot_refresh(supabase, user_id)
    except HTTPException:
        return []
    if not provider or not conn:
        return []

    config_service = CRMConfigurationService(supabase)
    config = await config_service.get_configuration(user_id, connection_id=str(conn["id"]))
    pipeline_id = config.default_pipeline_id if config else None

    extraction = MemoExtraction(**extraction_data)
    matches = await provider.find_matching_deals(extraction, limit=3, pipeline_id=pipeline_id)
    logger.info(
        "🔍 Match memo to deals",
        extra=log_domain(DOMAIN_MEMO, "match", memo_id=str(memo_id), match_count=len(matches)),
    )
    return matches


@router.get("/{memo_id}/preview", response_model=ApprovalPreview)
async def get_approval_preview(
    memo_id: UUID,
    deal_id: Optional[str] = None,
    create_new_deal: bool = False,
    skip_deal: bool = False,
    contact_id: Optional[str] = None,
    fresh: bool = False,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Get approval preview showing what will be updated in CRM.

    Contact-first: email / unique phone / preferred page id auto-lock the contact.
    Name matches return contact_candidates for confirmation (never auto-lock).
    With a locked contact and zero linked deals (and create_new_deal=false),
    preview is contact/company-only (skip_deal).
    """
    # Handle empty string from query param
    if deal_id == "":
        deal_id = None
    if contact_id == "":
        contact_id = None

    memo_data = await asyncio.to_thread(_require_readable_memo, supabase, str(memo_id), user_id)
    # A deal the rep picked for this call (not the memo's own): shown even where the company doesn't work by deal.
    deal_asked = bool(deal_id or create_new_deal) and not skip_deal

    deal_id, create_new_deal, contact_id = _preview_targets(
        memo_data, deal_id=deal_id, create_new_deal=create_new_deal, skip_deal=skip_deal, contact_id=contact_id
    )
    build = lambda: _build_approval_preview(  # noqa: E731
        supabase,
        memo_id=memo_id,
        memo_data=memo_data,
        user_id=user_id,
        deal_id=deal_id,
        create_new_deal=create_new_deal,
        skip_deal=skip_deal,
        contact_id=contact_id,
        deal_asked=deal_asked,
    )
    if fresh:
        preview = await build()
    else:
        key = _preview_key(user_id, memo_id, memo_data, deal_id, create_new_deal, skip_deal, contact_id, deal_asked)
        # A copy: what the cache holds is shared with the next caller.
        preview = (await _PREVIEW_CACHE.get_or_build(key, build)).model_copy(deep=True)

    # If a deal was explicitly selected, persist it to the memo record
    if deal_id:
        await asyncio.to_thread(
            update_memo_row,
            supabase,
            str(memo_id),
            {
                "matched_deal_id": deal_id,
                "matched_deal_name": preview.selected_deal.deal_name if preview.selected_deal else None,
                "is_new_deal": False,
            },
        )
    elif create_new_deal:
        await asyncio.to_thread(
            update_memo_row,
            supabase,
            str(memo_id),
            {"matched_deal_id": None, "matched_deal_name": None, "is_new_deal": True},
        )

    return preview


async def _build_approval_preview(
    supabase: Client,
    *,
    memo_id: UUID,
    memo_data: dict,
    user_id: str,
    deal_id: Optional[str],
    create_new_deal: bool,
    skip_deal: bool,
    contact_id: Optional[str],
    deal_asked: bool = False,
) -> ApprovalPreview:
    """What approving this memo would change in the CRM, read from the CRM as it is now."""
    extraction_data = memo_data.get("extraction")
    transcript = memo_data.get("transcript", "")
    
    if not extraction_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Memo extraction not available",
        )
    
    try:
        provider, conn = await get_memo_crm_or_none_with_hubspot_refresh(supabase, user_id)
    except HTTPException as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=e.detail,
        ) from e
    if not provider or not conn:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="CRM connection not found",
        )

    config_service = CRMConfigurationService(supabase)
    config = await config_service.get_configuration(
        user_id, connection_id=str(conn["id"]), fields_for=str(memo_data.get("user_id") or user_id)
    )
    if conn.get("provider") == "salesforce":
        default_fields = ["Name", "Amount", "CloseDate", "StageName", "Description"]
    elif conn.get("provider") == "pipedrive":
        default_fields = ["title", "value", "currency", "expected_close_date", "stage_id"]
    else:
        default_fields = ["dealname", "amount", "description", "closedate"]
    allowed_fields = (config.allowed_deal_fields or default_fields) if config else default_fields
    if conn.get("provider") == "hubspot":
        allowed_fields = normalize_hubspot_allowed_deal_fields(allowed_fields)
    allowed_contact_fields = (
        list(config.allowed_contact_fields) if config and config.allowed_contact_fields else []
    )
    allowed_company_fields = (
        list(config.allowed_company_fields) if config and config.allowed_company_fields else []
    )
    allowed_line_item_fields = (
        list(getattr(config, "allowed_line_item_fields", None) or [])
        if config
        else []
    )

    extraction = MemoExtraction(**extraction_data)
    pipeline_id = config.default_pipeline_id if config else None
    matches, identity = await _deals_and_identity(
        provider, extraction, pipeline_id=pipeline_id, contact_id=contact_id
    )
    # Salesforce stub returns None
    if identity is None:
        anchor = None
        contact_candidates = []
        selected_contact = None
    else:
        anchor = identity.selected
        contact_candidates = list(identity.candidates or [])
        selected_contact = anchor.to_contact_match() if anchor else None
    if anchor and anchor.deal_matches:
        seen: set[str] = set()
        merged: list = []
        for d in list(anchor.deal_matches) + list(matches):
            if d.deal_id in seen:
                continue
            seen.add(d.deal_id)
            merged.append(d)
        matches = merged[:5]

    selected_deal_id, create_new = resolve_preview_deal_selection(
        deal_id=deal_id,
        create_new_deal=bool(create_new_deal),
        has_selected_contact=selected_contact is not None,
        has_contact_candidates=bool(contact_candidates),
        linked_deal_count=len(anchor.deal_matches) if anchor else 0,
        skip_deal=skip_deal,
        linked_open_deal_ids=open_linked_deal_ids(anchor),
    )

    stage_kwargs, commitment_kwargs = await asyncio.gather(
        asyncio.to_thread(preview_stage_kwargs, supabase, memo=memo_data, connection=conn, config=config),
        asyncio.to_thread(commitment_preview_kwargs, supabase, memo=memo_data, connection=conn),
    )
    targets, selected_deal_id, create_new, skip_deal = _shown_targets(
        config, conn, selected_deal_id, create_new, skip_deal, asked_deal=deal_asked
    )
    # "Never create deals": a call with no deal is shown on the contact, as the approval will write it.
    if create_new and not create_new_deal and conn.get("provider") != "salesforce" and getattr(config, "deal_creation_rule", None) == "never":
        create_new, skip_deal = False, True
    extraction, commitment_kwargs = _proposed_tasks(extraction, commitment_kwargs, config, conn, skip_deal=skip_deal)
    try:
        logger.info(
            "👁️ Get approval preview",
            extra=log_domain(
                DOMAIN_MEMO,
                "preview",
                memo_id=str(memo_id),
                deal_id=selected_deal_id,
                contact_id=selected_contact.contact_id if selected_contact else None,
            ),
        )
        preview = await provider.build_preview(
            memo_id=memo_id,
            transcript=transcript,
            extraction=extraction,
            matched_deals=matches,
            selected_deal_id=selected_deal_id,
            allowed_fields=allowed_fields,
            allowed_contact_fields=allowed_contact_fields,
            allowed_company_fields=allowed_company_fields,
            allowed_line_item_fields=allowed_line_item_fields,
            default_stage_name=config.default_stage_name if config else None,
            default_pipeline_id=config.default_pipeline_id if config else None,
            default_stage_id=config.default_stage_id if config else None,
            selected_contact=selected_contact,
            contact_candidates=contact_candidates,
            create_new_deal=create_new,
            include_unchanged=replay_written_fields(memo_data.get("status")),
            skip_deal=skip_deal,
            **stage_kwargs,
            **commitment_kwargs,
        )
    except Exception as e:
        logger.exception("Preview failed for memo %s: %s", memo_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to build preview: {str(e)}",
        ) from e

    # Lost reasons for the extension's Lost picker - set here (not inside
    # build_preview, which is provider-generic) so the extension gets them
    # in the same round-trip as everything else. Falls back to the same
    # default crm_configurations ships with when there's no config row yet.
    _apply_call_targets(preview, targets, conn, config)
    preview.lost_reasons = list(
        config.lost_reasons if config and config.lost_reasons else
        ["No budget", "No response", "Chose a competitor", "Bad timing", "Not a fit"]
    )
    # Per-outcome gate (see compute_call_outcome_availability) - each button
    # only appears once its hs_lead_status mapping is configured AND still
    # valid against the live schema. Failure here (e.g. HubSpot API hiccup)
    # must not break the whole preview, so it degrades to "unavailable"
    # rather than raising.
    try:
        preview.call_outcome_availability = await provider.get_call_outcome_availability(
            lost_lead_status_value=config.lost_lead_status_value if config else None,
            on_hold_lead_status_value=config.on_hold_lead_status_value if config else None,
        )
    except Exception as e:
        logger.warning("Call outcome availability check failed for memo %s: %s", memo_id, e)
    return preview


def _apply_call_targets(preview: ApprovalPreview, targets, conn: dict, config=None) -> None:
    """Where the call is saved, on the preview; a record it isn't saved on is left alone (memo_approval), so none of its
    fields are proposed either. Also whether the island may offer to create the call's deal."""
    preview.call_targets = [t for t in CALL_TARGETS if t in targets]
    provider = (conn.get("provider") or "").lower()
    has_stage = provider != "pipedrive" or bool(config and (config.default_stage_id or config.default_stage_name))
    preview.deal_creatable = (
        provider in ("hubspot", "pipedrive")
        and "deal" in targets
        and after_call.normalize_rule(getattr(config, "deal_creation_rule", None)) == after_call.DEAL_RULE_ALWAYS
        and preview.selected_deal is None
        and preview.selected_contact is not None
        and has_stage
    )
    left_out = {obj for target, obj in (("contact", "contacts"), ("company", "companies")) if target not in targets}
    if left_out and conn.get("provider") != "salesforce":
        preview.proposed_updates = [u for u in preview.proposed_updates if (u.object_type or "deals") not in left_out]


def _shown_targets(config, conn: dict, selected_deal_id, create_new: bool, skip_deal: bool, *, asked_deal: bool):
    """Where the call is saved, and the deal choice as the approval will apply it: without "deal" no deal is shown,
    unless the rep picked one for this call (asked_deal), which then saves it on the deal too."""
    targets = call_targets_for(config)
    if asked_deal:
        return targets | {"deal"}, selected_deal_id, create_new, skip_deal
    if "deal" not in targets and conn.get("provider") != "salesforce":
        return targets, None, False, True
    return targets, selected_deal_id, create_new, skip_deal


def _proposed_tasks(
    extraction: MemoExtraction, commitment_kwargs: dict, config, conn: dict, *, skip_deal: bool
) -> tuple[MemoExtraction, dict]:
    """The review proposes no task when the company turned tasks off (crm_configurations.create_tasks), nor in
    Pipedrive when the call goes on no deal (it would land on the organization). The rep can still add one."""
    if proposes_tasks(config, conn.get("provider"), skip_deal=skip_deal):
        return extraction, commitment_kwargs
    off = {"commitment_tasks": []} if conn.get("provider") in TASK_CRMS else {}
    return extraction.model_copy(update={"nextSteps": []}), off


def _preview_targets(
    memo_data: dict,
    *,
    deal_id: Optional[str],
    create_new_deal: bool,
    skip_deal: bool,
    contact_id: Optional[str],
) -> tuple[Optional[str], bool, Optional[str]]:
    """The deal and contact a preview is about: what was asked for, else what the memo has."""
    if skip_deal:
        return None, False, contact_id or (memo_data.get("hubspot_contact_id") or "").strip() or None
    if not deal_id and not create_new_deal:
        deal_id = (memo_data.get("hubspot_deal_id") or "").strip() or None
    if not contact_id:
        contact_id = (memo_data.get("hubspot_contact_id") or "").strip() or None
    return deal_id, create_new_deal, contact_id


def _preview_key(user_id, memo_id, memo_data, deal_id, create_new_deal, skip_deal, contact_id, deal_asked=False) -> tuple:
    return (
        str(user_id), str(memo_id), memo_fingerprint(memo_data), deal_id, bool(create_new_deal), bool(skip_deal), contact_id,
        bool(deal_asked),
    )


_PREVIEW_CACHE: PreviewCache = PreviewCache()
_PREWARM_SLOTS = asyncio.Semaphore(3)
_prewarm_tasks: set = set()
# Triggers of a first extraction: the memo is about to be opened. A reprocess or backfill is not.
PREWARM_TRIGGERS = frozenset({"extract", "upload"})


async def prewarm_approval_preview(supabase: Client, memo_id: str, user_id: str) -> None:
    """Builds the preview of a freshly extracted memo with a locked contact, so the first request
    for it (the island asks a second or two after) finds it ready. Best effort: any failure is
    only logged, and the request then builds it as it always did."""
    try:
        async with _PREWARM_SLOTS:
            memo_data = await asyncio.to_thread(_require_readable_memo, supabase, memo_id, user_id)
            if memo_data.get("status") != "pending_review" or not memo_data.get("extraction"):
                return
            deal_id, create_new_deal, contact_id = _preview_targets(
                memo_data, deal_id=None, create_new_deal=False, skip_deal=False, contact_id=None
            )
            if not contact_id:
                return
            key = _preview_key(user_id, memo_id, memo_data, deal_id, create_new_deal, False, contact_id)
            await _PREVIEW_CACHE.get_or_build(
                key,
                lambda: _build_approval_preview(
                    supabase,
                    memo_id=UUID(memo_id),
                    memo_data=memo_data,
                    user_id=user_id,
                    deal_id=deal_id,
                    create_new_deal=create_new_deal,
                    skip_deal=False,
                    contact_id=contact_id,
                ),
            )
    except Exception:
        logger.warning("preview prewarm failed for memo %s", memo_id, exc_info=True)


async def prewarm_approval_preview_after_c04(supabase: Client, memo_id: str, user_id: str) -> None:
    """C04 adds the call's dated tasks to the memo about a second after it turns ready, and the preview shows them:
    the preview built at "ready" then no longer matches the memo, and the island's request built it again (1-1.8 s on
    2026-11-17's calls). Built again as soon as C04 lands, that request finds it ready or joins the build."""
    from app.services.followup import C04_WAIT_S, _c04_task

    c04 = _c04_task(memo_id)
    if c04 is None:
        return
    await asyncio.wait({c04}, timeout=C04_WAIT_S)
    await prewarm_approval_preview(supabase, memo_id, user_id)


def schedule_preview_prewarm(supabase: Client, memo_id: str, user_id: str) -> None:
    """The preview as the memo is now, and again once C04 has added its tasks (when a C04 run is going)."""
    loop = asyncio.get_running_loop()
    for prewarm in (prewarm_approval_preview, prewarm_approval_preview_after_c04):
        task = loop.create_task(prewarm(supabase, memo_id, user_id))
        _prewarm_tasks.add(task)
        task.add_done_callback(_prewarm_tasks.discard)


async def _deals_and_identity(provider, extraction, *, pipeline_id, contact_id):
    """The deals to offer and the contact the memo belongs to.

    With a locked contact its own linked deals are the picker, so the fuzzy name search (which
    fans out to every contact sharing the name) only runs when that contact has none. Without a
    locked contact the two searches are independent and run together."""
    identity_call = provider.resolve_identity(
        extraction, limit_deals=5, pipeline_id=pipeline_id, preferred_contact_id=contact_id
    )
    if not contact_id:
        matches, identity = await asyncio.gather(
            provider.find_matching_deals(extraction, limit=5, pipeline_id=pipeline_id), identity_call
        )
        return matches, identity
    identity = await identity_call
    anchor = identity.selected if identity is not None else None
    if anchor is not None and anchor.deal_matches:
        return [], identity
    # The contact is locked and has no deals: the fuzzy search starts from it instead of finding it again.
    matches = await provider.find_matching_deals(
        extraction, limit=5, pipeline_id=pipeline_id, known_anchor=anchor
    )
    return matches, identity


@router.post("/{memo_id}/preview", response_model=ApprovalPreview)
async def post_approval_preview(
    memo_id: UUID,
    payload: Optional[PreviewRequest] = None,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Get approval preview with optional edited extraction.
    Use this when the user has edited extraction in the UI before confirming.
    """
    deal_id = payload.deal_id if payload else None
    create_new_deal = bool(payload.create_new_deal) if payload else False
    skip_deal = bool(payload.skip_deal) if payload else False
    deal_asked = bool(deal_id or create_new_deal) and not skip_deal
    contact_id = payload.contact_id if payload else None
    if deal_id == "":
        deal_id = None
    if contact_id == "":
        contact_id = None

    memo_data = _require_readable_memo(supabase, str(memo_id), user_id)
    if skip_deal:
        deal_id = None
        create_new_deal = False
    elif not deal_id and not create_new_deal:
        deal_id = (memo_data.get("hubspot_deal_id") or "").strip() or None
    if not contact_id:
        contact_id = (memo_data.get("hubspot_contact_id") or "").strip() or None
    extraction_data = payload.extraction if (payload and payload.extraction) else memo_data.get("extraction")
    transcript = memo_data.get("transcript", "")

    if not extraction_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Memo extraction not available")

    try:
        provider, conn = await get_memo_crm_or_none_with_hubspot_refresh(supabase, user_id)
    except HTTPException as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=e.detail,
        ) from e
    if not provider or not conn:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="CRM connection not found")

    config_service = CRMConfigurationService(supabase)
    config = await config_service.get_configuration(
        user_id, connection_id=str(conn["id"]), fields_for=str(memo_data.get("user_id") or user_id)
    )
    if conn.get("provider") == "salesforce":
        default_fields = ["Name", "Amount", "CloseDate", "StageName", "Description"]
    elif conn.get("provider") == "pipedrive":
        default_fields = ["title", "value", "currency", "expected_close_date", "stage_id"]
    else:
        default_fields = ["dealname", "amount", "description", "closedate"]
    allowed_fields = (config.allowed_deal_fields or default_fields) if config else default_fields
    if conn.get("provider") == "hubspot":
        allowed_fields = normalize_hubspot_allowed_deal_fields(allowed_fields)

    extraction = MemoExtraction(**extraction_data)
    pipeline_id = config.default_pipeline_id if config else None
    matches = await provider.find_matching_deals(extraction, limit=5, pipeline_id=pipeline_id)
    identity = await provider.resolve_identity(
        extraction,
        limit_deals=5,
        pipeline_id=pipeline_id,
        preferred_contact_id=contact_id,
    )
    if identity is None:
        anchor = None
        contact_candidates = []
        selected_contact = None
    else:
        anchor = identity.selected
        contact_candidates = list(identity.candidates or [])
        selected_contact = anchor.to_contact_match() if anchor else None
    if anchor and anchor.deal_matches:
        seen: set[str] = set()
        merged: list = []
        for d in list(anchor.deal_matches) + list(matches):
            if d.deal_id in seen:
                continue
            seen.add(d.deal_id)
            merged.append(d)
        matches = merged[:5]

    selected_deal_id, create_new = resolve_preview_deal_selection(
        deal_id=deal_id,
        create_new_deal=create_new_deal,
        has_selected_contact=selected_contact is not None,
        has_contact_candidates=bool(contact_candidates),
        linked_deal_count=len(anchor.deal_matches) if anchor else 0,
        skip_deal=skip_deal,
        linked_open_deal_ids=open_linked_deal_ids(anchor),
    )
    targets, selected_deal_id, create_new, skip_deal = _shown_targets(
        config, conn, selected_deal_id, create_new, skip_deal, asked_deal=deal_asked
    )
    if create_new and not create_new_deal and conn.get("provider") != "salesforce" and getattr(config, "deal_creation_rule", None) == "never":
        create_new, skip_deal = False, True

    extraction, commitment_kwargs = _proposed_tasks(
        extraction,
        commitment_preview_kwargs(supabase, memo=memo_data, connection=conn),
        config,
        conn,
        skip_deal=skip_deal,
    )
    try:
        preview = await provider.build_preview(
            memo_id=memo_id,
            transcript=transcript,
            extraction=extraction,
            matched_deals=matches,
            selected_deal_id=selected_deal_id,
            allowed_fields=allowed_fields,
            allowed_contact_fields=(
                list(config.allowed_contact_fields) if config and config.allowed_contact_fields else []
            ),
            allowed_company_fields=(
                list(config.allowed_company_fields) if config and config.allowed_company_fields else []
            ),
            allowed_line_item_fields=(
                list(getattr(config, "allowed_line_item_fields", None) or []) if config else []
            ),
            default_stage_name=config.default_stage_name if config else None,
            default_pipeline_id=config.default_pipeline_id if config else None,
            default_stage_id=config.default_stage_id if config else None,
            selected_contact=selected_contact,
            contact_candidates=contact_candidates,
            create_new_deal=create_new,
            include_unchanged=replay_written_fields(memo_data.get("status")),
            skip_deal=skip_deal,
            **preview_stage_kwargs(supabase, memo=memo_data, connection=conn, config=config),
            **commitment_kwargs,
        )
    except Exception as e:
        logger.exception("Preview failed for memo %s: %s", memo_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to build preview: {str(e)}",
        ) from e

    _apply_call_targets(preview, targets, conn, config)
    preview.lost_reasons = list(
        config.lost_reasons if config and config.lost_reasons else
        ["No budget", "No response", "Chose a competitor", "Bad timing", "Not a fit"]
    )
    try:
        preview.call_outcome_availability = await provider.get_call_outcome_availability(
            lost_lead_status_value=config.lost_lead_status_value if config else None,
            on_hold_lead_status_value=config.on_hold_lead_status_value if config else None,
        )
    except Exception as e:
        logger.warning("Call outcome availability check failed for memo %s: %s", memo_id, e)

    return preview


@router.post("/{memo_id}/cleanup-orphans")
async def cleanup_orphans(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Clean up orphaned CRM records for a memo.
    
    Finds company/contact records created for this memo that don't have
    an associated deal (orphans) and optionally deletes them from HubSpot.
    
    This is useful when a sync fails partway through, leaving orphaned records.
    """
    # Verify memo belongs to user
    memo_result = supabase.table("memos").select("*").eq("id", str(memo_id)).eq("user_id", user_id).single().execute()
    
    if not memo_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    
    memo_data = memo_result.data
    
    # Check if HubSpot is connected
    try:
        from app.services.hubspot.oauth import ensure_fresh_hubspot_connection

        conn_result = supabase.table("crm_connections").select("*").eq(
            "user_id", user_id
        ).eq("provider", "hubspot").eq("status", "connected").single().execute()
        
        if not conn_result.data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HubSpot connection not found",
            )
        
        connection = ensure_fresh_hubspot_connection(supabase, conn_result.data)
        connection_id = connection["id"]
        access_token = connection["access_token"]
    except HTTPException:
        raise
    except Exception as e:
        error_str = str(e)
        if "no rows" in error_str.lower() or "PGRST116" in error_str:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HubSpot connection not found",
            )
        raise
    
    # Get CRM updates for this memo
    crm_updates_service = CRMUpdatesService(supabase)
    updates_data = await crm_updates_service.get_memo_updates(str(memo_id))
    
    # Find successful company/contact creations without successful deal creation
    company_id = None
    contact_id = None
    deal_created = False
    
    for update in updates_data:
        if update.get("status") == "success":
            action_type = update.get("action_type")
            data = update.get("data", {})
            
            if action_type == "upsert_company" and "company_id" in data:
                company_id = data["company_id"]
            elif action_type == "upsert_contact" and "contact_id" in data:
                contact_id = data["contact_id"]
            elif action_type in ["create_deal", "update_deal"]:
                deal_created = True
    
    # If deal was created, no orphans exist
    if deal_created:
        return {
            "message": "No orphans found - deal was successfully created",
            "orphans_cleaned": 0,
        }
    
    # Clean up orphans
    cleaned = []
    
    if company_id:
        try:
            client = HubSpotClient(access_token)
            await client.delete(f"/crm/v3/objects/companies/{company_id}")
            cleaned.append({"type": "company", "id": company_id})
        except Exception as e:
            # Log but don't fail
            pass
    
    if contact_id:
        try:
            client = HubSpotClient(access_token)
            await client.delete(f"/crm/v3/objects/contacts/{contact_id}")
            cleaned.append({"type": "contact", "id": contact_id})
        except Exception as e:
            # Log but don't fail
            pass
    
    return {
        "message": f"Cleaned up {len(cleaned)} orphaned records",
        "orphans_cleaned": len(cleaned),
        "cleaned": cleaned,
    }


@router.post("/{memo_id}/reject", response_model=Memo)
async def reject_memo(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Reject a memo.
    
    Marks the memo as rejected. No CRM update happens.
    This is a final state - rejected memos cannot be approved later.
    """
    # Get memo
    memo_result = supabase.table("memos").select("*").eq("id", str(memo_id)).eq("user_id", user_id).single().execute()
    
    if not memo_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    
    memo_data = memo_result.data
    
    # Check if already rejected
    if memo_data.get("status") == "rejected":
        # Already rejected, return existing (idempotent)
        return Memo(
            id=memo_data["id"],
            userId=memo_data["user_id"],
            audioUrl=memo_data.get("audio_url") or "",
            audioDuration=memo_data["audio_duration"],
            status=memo_data["status"],
            transcript=memo_data.get("transcript"),
            transcriptConfidence=memo_data.get("transcript_confidence"),
            extraction=memo_data.get("extraction"),
            errorMessage=memo_data.get("error_message"),
            createdAt=memo_data["created_at"],
            processedAt=memo_data.get("processed_at"),
            approvedAt=memo_data.get("approved_at"),
        )
    
    # Check if already approved (cannot reject approved memos)
    if memo_data.get("status") == "approved":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot reject an already approved memo",
        )
    
    # Update status to rejected
    from datetime import datetime
    supabase.table("memos").update({
        "status": "rejected",
    }).eq("id", str(memo_id)).execute()
    
    # Return updated memo
    updated_result = supabase.table("memos").select("*").eq("id", str(memo_id)).single().execute()
    updated_memo = updated_result.data
    
    return Memo(
        id=updated_memo["id"],
        userId=updated_memo["user_id"],
        audioUrl=updated_memo["audio_url"],
        audioDuration=updated_memo["audio_duration"],
        status=updated_memo["status"],
        transcript=updated_memo.get("transcript"),
        transcriptConfidence=updated_memo.get("transcript_confidence"),
        extraction=updated_memo.get("extraction"),
        errorMessage=updated_memo.get("error_message"),
        createdAt=updated_memo["created_at"],
        processedAt=updated_memo.get("processed_at"),
        approvedAt=updated_memo.get("approved_at"),
    )


@router.delete("/{memo_id}")
async def delete_memo(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Delete a memo and its audio file. The recorder can; so can an owner or admin of the same company.

    Permanently removes the memo record and associated audio file from storage.
    crm_updates rows for this memo are removed too (ON DELETE CASCADE on
    crm_updates.memo_id) - this is intentional, not a bug: if a user deletes a
    memo (including for a data-deletion/GDPR request), its audit trail should
    not survive the memo. There is currently no separate, PII-free record of
    "a sync happened" that outlives the memo - if that's ever needed, it has
    to be a distinct table that doesn't key off personal data, not a change to
    this cascade. Tracked as debt, not implemented.
    """
    # Your own memo, or one of your company's when you are its owner or admin (a teammate with
    # team visibility only reads: it never deletes). Anyone else gets the same 404 as a missing memo.
    memo_data = _require_readable_memo(supabase, str(memo_id), user_id)
    audio_url = memo_data.get("audio_url")
    
    # Delete audio file from storage
    if audio_url:
        try:
            from app.services.storage import StorageService
            storage_service = StorageService(supabase)
            await storage_service.delete_audio(audio_url)
        except Exception as e:
            # Log error but continue with memo deletion
            print(f"Failed to delete audio file: {e}")
    
    # Delete memo record
    supabase.table("memos").delete().eq("id", str(memo_id)).execute()
    
    return {"success": True, "message": "Memo deleted"}


class ConfirmTranscriptRequest(BaseModel):
    """Request body for confirming transcript (optionally with user edits)"""
    transcript: Optional[str] = None  # If provided, updates memo transcript before extraction


_TRANSIENT_NETWORK_ERRORS = (HttpcoreReadError, ConnectionError, OSError)
try:
    import httpx
    _TRANSIENT_NETWORK_ERRORS = _TRANSIENT_NETWORK_ERRORS + (httpx.ReadError, httpx.ConnectError)
except ImportError:
    pass


@router.post("/{memo_id}/confirm-transcript")
async def confirm_transcript(
    memo_id: UUID,
    body: ConfirmTranscriptRequest = Body(default=ConfirmTranscriptRequest()),
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    User has reviewed the transcript. Optionally accept transcript edits, then trigger AI extraction.
    
    Legacy: memos still in pending_transcript are auto-confirmed by clients; this endpoint remains for compatibility.
    """
    max_retries = 3
    last_error = None
    for attempt in range(max_retries):
        try:
            memo_result = supabase.table("memos").select("*").eq("id", str(memo_id)).eq("user_id", user_id).single().execute()

            if not memo_result.data:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memo not found")

            memo_data = memo_result.data
            if memo_data.get("status") == "extracting":
                return {"status": "extracting", "message": "AI extraction started"}

            if memo_data.get("status") == "pending_review":
                return {"status": "pending_review", "message": "Transcript already confirmed"}

            if memo_data.get("status") != "pending_transcript":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Memo is not awaiting transcript review. Status: " + str(memo_data.get("status")),
                )

            transcript = (body.transcript or "").strip() or memo_data.get("transcript") or ""
            if not transcript:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Transcript is required",
                )

            field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)

            # Update transcript + status (avoids duplicate work on retry)
            from datetime import datetime
            update_payload = {"status": "extracting", "processing_started_at": datetime.utcnow().isoformat()}
            if body.transcript is not None and body.transcript.strip():
                update_payload["transcript"] = body.transcript.strip()

            supabase.table("memos").update(update_payload).eq("id", str(memo_id)).execute()

            source_type = memo_data.get("source_type") or memo_data.get("source") or "voice_memo"
            if source_type not in ("voice_memo", "meeting_transcript", "hubspot_call"):
                source_type = "voice_memo"
            extraction_service = ExtractionService()
            asyncio.create_task(
                extract_memo_async(
                    str(memo_id), user_id, transcript, supabase,
                    extraction_service, field_specs, source_type=source_type,
                    trigger="confirm_transcript",
                    call_date=_call_date_from_memo(memo_data),
                )
            )

            return {"status": "extracting", "message": "AI extraction started"}

        except HTTPException:
            raise
        except _TRANSIENT_NETWORK_ERRORS as e:
            last_error = e
            if attempt < max_retries - 1:
                await asyncio.sleep(0.5 * (attempt + 1))
            else:
                logger.warning("confirm-transcript: connection reset/network error after %d retries: %s", max_retries, e)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Temporary network error. Please try again.",
                ) from e


@router.post("/{memo_id}/re-extract", response_model=Memo)
async def re_extract_memo(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """
    Re-extract structured data from a memo's transcript.

    Re-runs EXTRACTION_MODEL (Gemini 3.5 Flash Lite via OpenRouter by default)
    on the existing transcript. Useful when the initial extraction was
    incorrect or incomplete.

    Requires:
    - Memo must have a transcript
    - Memo must not be approved (to prevent overwriting approved data)
    """
    # Get memo
    memo_result = supabase.table("memos").select("*").eq("id", str(memo_id)).eq("user_id", user_id).single().execute()
    
    if not memo_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memo not found",
        )
    
    memo_data = memo_result.data
    transcript = memo_data.get("transcript")
    
    if not transcript:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Memo does not have a transcript. Cannot re-extract.",
        )
    
    # Check if already approved (prevent overwriting approved data)
    if memo_data.get("status") == "approved":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot re-extract an approved memo. Please reject it first if you need to change the extraction.",
        )

    await reextract_memo_row(supabase, memo_data)
    updated_result = supabase.table("memos").select("*").eq("id", str(memo_id)).single().execute()
    return _memo_from_row(updated_result.data)


async def reextract_memo_row(supabase: Client, memo_data: dict, *, trigger: str = "re_extract") -> None:
    """Run today's extraction pipeline on a memo's stored transcript, as its author: CRM
    fields (their role's), post-extraction hooks (score, meeting proposal, patterns),
    follow-up and the intelligence queue. Raises HTTPException 409 when the memo is already
    being processed and 500 when extraction fails (the memo is then marked failed).
    Callers check the transcript and the approved status first."""
    memo_id = str(memo_data["id"])
    user_id = str(memo_data["user_id"])
    transcript = memo_data.get("transcript")
    field_specs = await _curated_field_specs_for_primary_crm(supabase, user_id)

    from app.services.pipeline_lease import (
        acquire_pipeline_run,
        release_pipeline_run,
        run_record,
        update_memo_row,
    )

    run_id = acquire_pipeline_run(supabase, str(memo_id), trigger)
    if not run_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This memo is already being processed.",
        )

    # Fetch user glossary for LLM correction
    glossary_service = GlossaryService(supabase)
    glossary = await glossary_service.get_user_glossary(user_id)

    from datetime import datetime
    t0 = time.perf_counter()
    started_at = datetime.utcnow().isoformat()
    update_memo_row(supabase, str(memo_id), {
        "status": "extracting",
        "error_message": None,
    })

    from app.services.pipeline_meta import (
        extraction_source_type,
        persist_pipeline_meta,
        pipeline_run,
    )
    from app.services.extraction_context import load_extraction_llm_context
    from app.services.session_entities import load_stt_profile
    from app.services.transcript_sanitize import (
        extraction_complete_update,
        is_two_party_source,
        prepare_transcript_for_extraction_async,
        speakers_are_verified,
    )

    source_type = extraction_source_type(
        memo_data.get("source_type") or memo_data.get("source")
    )
    call_date = _call_date_from_memo(memo_data)
    stages: list = []
    try:
        product_context, existing_values = await load_extraction_llm_context(
            supabase, user_id, memo_data=memo_data, field_specs=field_specs
        )
        profile = load_stt_profile(supabase, user_id)
        with pipeline_run(run_id=run_id, trigger=trigger) as stages:
            stored_transcript = transcript
            transcript, glossary_text = await prepare_transcript_for_extraction_async(
                transcript,
                glossary,
                existing_values,
                extra_names=[profile.get("full_name"), profile.get("company_name")],
                two_party=is_two_party_source(source_type),
                speakers_verified=speakers_are_verified(memo_data.get("transcript_stt_meta")),
            )
            if transcript != stored_transcript:
                update_memo_row(supabase, str(memo_id), {"transcript": transcript})
            extraction_service = ExtractionService()
            extraction = await extraction_service.extract(
                transcript, field_specs,
                glossary_text=glossary_text,
                source_context=source_type,
                product_context=product_context,
                existing_values=existing_values,
                call_date=call_date,
                user_notes=memo_data.get("user_notes"),
            )
    except Exception as e:
        err_msg = str(e)
        logger.exception("Re-extract failed for memo %s: %s", memo_id, e)
        hint = " Check OPENROUTER_API_KEY in backend .env and restart the server." if "401" in err_msg else ""
        update_memo_row(supabase, str(memo_id), {
            "status": "failed",
            "error_message": f"Extraction failed: {err_msg}",
        })
        persist_pipeline_meta(
            supabase,
            str(memo_id),
            stages,
            run=run_record(run_id, trigger, started_at, t0, "failed"),
        )
        release_pipeline_run(supabase, str(memo_id), run_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Re-extraction failed: {err_msg}{hint}",
        ) from e

    update_memo_row(supabase, str(memo_id), {
        **extraction_complete_update(
            # The salesperson is never the contact (see without_rep_as_contact).
            without_rep_as_contact(extraction.model_dump(), (profile or {}).get("full_name")),
            datetime.utcnow().isoformat(),
        ),
        "error_message": None,
    })
    persist_pipeline_meta(
        supabase,
        str(memo_id),
        stages,
        run=run_record(run_id, trigger, started_at, t0, "ok"),
    )
    schedule_followup(supabase, str(memo_id), company_id=memo_data.get("company_id"))
    from app.services.memo_extraction_hooks import run_post_extraction_hooks

    run_post_extraction_hooks(
        supabase,
        memo_id=str(memo_id),
        extraction=extraction.model_dump(),
        memo=memo_data,
    )
    from app.services.intelligence.worker import record_enqueue
    record_enqueue(
        supabase,
        {"id": str(memo_id), "user_id": user_id, "extraction": extraction.model_dump()},
    )
    release_pipeline_run(supabase, str(memo_id), run_id)


@router.post("/{memo_id}/re-transcribe", response_model=Memo)
async def re_transcribe_memo(
    memo_id: UUID,
    supabase: Client = Depends(get_supabase),
    user_id: str = Depends(get_user_id),
):
    """Re-run STT from the stored call recording (or re-fetch HubSpot if missing)."""
    memo_result = (
        supabase.table("memos")
        .select("*")
        .eq("id", str(memo_id))
        .eq("user_id", user_id)
        .single()
        .execute()
    )
    if not memo_result.data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memo not found")

    memo_data = memo_result.data
    if memo_data.get("status") == "approved":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot re-transcribe an approved memo. Reject it first if you need a new transcript.",
        )
    if not can_retranscribe(
        {**memo_data, "recording_path": recording_path_for_memo(memo_data, supabase)}
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Re-transcribe is only available for call recordings.",
        )

    if memo_data.get("status") in ("transcribing", "uploading", "extracting"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This memo is already being processed.",
        )

    source = (memo_data.get("source") or memo_data.get("source_type") or "").strip()
    path = recording_path_for_memo(memo_data, supabase)
    stored: Optional[bytes] = None
    if path:
        try:
            stored = StorageService(supabase).download_call_recording(path)
        except Exception:
            stored = None
    if source == "vocify_call" and not stored:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording file not found.",
        )

    supabase.table("memos").update(
        {
            "status": "transcribing",
            "transcript": None,
            "transcript_confidence": None,
            "extraction": None,
            "error_message": None,
            "processed_at": None,
            "processing_started_at": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("id", str(memo_id)).execute()

    if source == "vocify_call":
        from app.services.telephony.call_processor import process_vocify_call_background

        found = (
            supabase.table("outbound_calls")
            .select("carrier_call_id,recording_duration")
            .eq("memo_id", str(memo_id))
            .limit(1)
            .execute()
        )
        call = (found.data or [None])[0] or {}
        call_sid = str(call.get("carrier_call_id") or "retranscribe")
        duration = float(call.get("recording_duration") or memo_data.get("audio_duration") or 1.0)
        asyncio.create_task(
            process_vocify_call_background(
                str(memo_id), user_id, call_sid, stored, duration, supabase
            )
        )
    else:
        from app.services.hubspot.oauth import ensure_fresh_hubspot_connection
        from app.services.hubspot.call_processor import process_hubspot_call_background

        call_id = (memo_data.get("hubspot_engagement_id") or "").strip()
        conn_result = (
            supabase.table("crm_connections")
            .select("id, access_token, refresh_token, token_expires_at, status")
            .eq("user_id", user_id)
            .eq("provider", "hubspot")
            .limit(1)
            .execute()
        )
        rows = conn_result.data or []
        if not rows or rows[0].get("status") != "connected":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HubSpot connection not found. Please connect your HubSpot account first.",
            )
        try:
            connection = ensure_fresh_hubspot_connection(supabase, rows[0])
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"HubSpot authorization expired. Please reconnect HubSpot. ({e})",
            ) from e
        access_token = (connection.get("access_token") or "").strip()
        if not access_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="HubSpot access token is missing",
            )
        asyncio.create_task(
            process_hubspot_call_background(
                str(memo_id),
                user_id,
                access_token,
                call_id,
                supabase,
                audio_bytes=stored,
            )
        )

    updated_result = (
        supabase.table("memos").select("*").eq("id", str(memo_id)).single().execute()
    )
    return _memo_from_row(updated_result.data, supabase=supabase)

