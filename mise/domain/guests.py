from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.models import AuditLog, GuestReview, OutreachCampaign, Reservation, RestaurantTenant


def get_guest_reviews(
    db: Session,
    tenant: RestaurantTenant,
    unanswered_only: bool = False,
    max_rating: int | None = None,
) -> dict[str, Any]:
    """Fetch multi-platform guest reviews, average rating, and priority items needing replies."""
    stmt = select(GuestReview).where(GuestReview.tenant_id == tenant.id)
    if unanswered_only:
        stmt = stmt.where(GuestReview.reply_status == "unanswered")
    if max_rating is not None:
        stmt = stmt.where(GuestReview.rating <= max_rating)
    reviews = list(db.scalars(stmt.order_by(GuestReview.created_at.desc())).all())

    all_reviews = list(db.scalars(select(GuestReview).where(GuestReview.tenant_id == tenant.id)).all())
    avg_rating = round(sum(r.rating for r in all_reviews) / len(all_reviews), 2) if all_reviews else 0.0
    unanswered_count = sum(1 for r in all_reviews if r.reply_status == "unanswered")
    negative_unanswered = sum(1 for r in all_reviews if r.reply_status == "unanswered" and r.rating <= 3)

    return {
        "tenant": tenant.name,
        "average_rating": avg_rating,
        "total_reviews": len(all_reviews),
        "unanswered_count": unanswered_count,
        "negative_unanswered_count": negative_unanswered,
        "reviews": [
            {
                "review_id": r.id,
                "platform": r.platform,
                "author_name": r.author_name,
                "rating": r.rating,
                "sentiment": r.sentiment,
                "comment": r.comment,
                "reply_status": r.reply_status,
                "reply_text": r.reply_text,
            }
            for r in reviews
        ],
    }


def get_reservations_overview(
    db: Session,
    tenant: RestaurantTenant,
    target_date: str | None = None,
) -> dict[str, Any]:
    """Inspect today's or a specific date's reservation book, covers, VIPs, and dietary notes."""
    day = date.fromisoformat(target_date) if target_date else date.today()
    rows = list(
        db.scalars(
            select(Reservation)
            .where(
                Reservation.tenant_id == tenant.id,
                Reservation.reservation_date == day,
            )
            .order_by(Reservation.slot_time)
        ).all()
    )
    active_rows = [r for r in rows if r.status != "cancelled"]
    total_covers = sum(r.party_size for r in active_rows)
    vip_parties = [r for r in active_rows if r.vip_flag]
    utilization_pct = round((total_covers / max(1, tenant.seats * 2)) * 100.0, 1)  # assumes 2 turns

    return {
        "tenant": tenant.name,
        "date": day.isoformat(),
        "restaurant_seats": tenant.seats,
        "confirmed_parties": len(active_rows),
        "total_covers": total_covers,
        "estimated_turn_utilization_pct": utilization_pct,
        "vip_count": len(vip_parties),
        "reservations": [
            {
                "reservation_id": r.id,
                "slot_time": r.slot_time,
                "guest_name": r.guest_name,
                "party_size": r.party_size,
                "vip_flag": r.vip_flag,
                "dietary_notes": r.dietary_notes,
                "status": r.status,
            }
            for r in rows
        ],
    }


def publish_review_reply(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    review_id: str,
    reply_text: str,
    actor: str = "agent",
) -> dict[str, Any]:
    """Publish a crafted owner response to Google/Yelp/OpenTable."""
    review = db.scalar(
        select(GuestReview).where(
            GuestReview.id == review_id,
            GuestReview.tenant_id == tenant.id,
        )
    )
    if review is None:
        raise ValueError(f"Review '{review_id}' not found for tenant '{tenant.slug}'.")

    receipt = connectors.messaging.publish_review_reply(
        tenant_slug=tenant.slug,
        platform=review.platform,
        review_id=review.id,
        reply_text=reply_text,
    )
    review.reply_text = reply_text
    review.reply_status = "published"

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="publish_review_reply",
            domain="guests",
            details_json={
                "review_id": review.id,
                "platform": review.platform,
                "rating": review.rating,
                "external_id": receipt.external_id,
            },
        )
    )
    db.flush()
    return {
        "review_id": review.id,
        "platform": review.platform,
        "author_name": review.author_name,
        "reply_status": review.reply_status,
        "reply_text": reply_text,
        "external_id": receipt.external_id,
        "dispatch_message": receipt.message,
    }


def launch_guest_outreach_campaign(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    title: str,
    segment: str,
    channel: str,
    message_body: str,
    estimated_recipients: int = 85,
    actor: str = "agent",
) -> dict[str, Any]:
    """Send a targeted guest email/SMS outreach campaign (always HITL-gated)."""
    receipt = connectors.messaging.send_campaign(
        tenant_slug=tenant.slug,
        channel=channel,
        segment=segment,
        title=title,
        body=message_body,
        recipients=estimated_recipients,
    )
    campaign = OutreachCampaign(
        tenant_id=tenant.id,
        title=title,
        segment=segment,
        channel=channel,
        message_body=message_body,
        estimated_recipients=estimated_recipients,
        status="sent",
    )
    db.add(campaign)
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="launch_guest_outreach_campaign",
            domain="guests",
            details_json={
                "campaign_id": campaign.id,
                "title": title,
                "segment": segment,
                "channel": channel,
                "estimated_recipients": estimated_recipients,
                "external_id": receipt.external_id,
            },
        )
    )
    db.flush()
    return {
        "campaign_id": campaign.id,
        "title": title,
        "segment": segment,
        "channel": channel,
        "estimated_recipients": estimated_recipients,
        "external_id": receipt.external_id,
        "dispatch_message": receipt.message,
    }
