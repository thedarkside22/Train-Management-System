"""
reservation_route.py - Ticket Booking by Ziyad
POST (book), GET list, GET by id, GET by reference
Sprint 3 - Azzam: DELETE (cancel) with seat reallocation + refund logic
"""

import math
import random
import string
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from auth import get_current_user
from database import get_db
from models import Passenger, Reservation, ReservationStatus, Schedule
from schemas import (
    BookingConfirmation,
    CancellationResponse,
    ReservationCreate,
    mask_national_id,
)

router = APIRouter(prefix="/reservations", tags=["Reservations"])


def _gen_ref() -> str:
    return "TRN-" + ''.join(random.choices(string.ascii_uppercase+string.digits, k=6))


def complete_past_reservations(db: Session) -> int:
    """Mark confirmed bookings as completed once the day of their trip has passed.

    Called before reservations are read, so the status is always up to date
    without needing a background job.
    """
    past_trips = select(Schedule.id).where(Schedule.departure_date < date.today())
    changed = db.query(Reservation).filter(
        Reservation.status == ReservationStatus.CONFIRMED,
        Reservation.schedule_id.in_(past_trips),
    ).update({Reservation.status: ReservationStatus.COMPLETED}, synchronize_session=False)
    if changed:
        db.commit()
    return changed


def _reservation_dict(r) -> dict:
    return {
        "id": r.id, "booking_reference": r.booking_reference,
        "status": r.status.value, "price_paid": r.price_paid,
        "booked_at": r.booked_at.isoformat() if r.booked_at else None,
        "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else None,
        "passenger_name": r.passenger.full_name,
        "passenger_national_id": mask_national_id(r.passenger.national_id),
        "schedule_origin": r.schedule.origin,
        "schedule_destination": r.schedule.destination,
        "departure_date": str(r.schedule.departure_date),
        "departure_time": str(r.schedule.departure_time),
        "train_name": r.schedule.train.name,
        "remaining_seats": r.schedule.available_seats
    }


@router.post("/", response_model=BookingConfirmation, status_code=201)
def book_ticket(data: ReservationCreate, db:Session=Depends(get_db), user=Depends(get_current_user)):
    passenger = db.query(Passenger).filter(Passenger.id == data.passenger_id).first()
    if not passenger:
        raise HTTPException(404, f"Passenger {data.passenger_id} not found. Register them first.")
    

    # Lock the trip's row until this booking commits, so two requests cannot
    # both see the last free seat. No joinedload here: PostgreSQL refuses
    # FOR UPDATE on the outer join it would add. (SQLite ignores the lock.)
    schedule = db.query(Schedule).filter(Schedule.id == data.schedule_id)\
                .with_for_update().first()
    if not schedule:
        raise HTTPException(404, f"Schedule {data.schedule_id} not found")

    if schedule.departure_date < date.today():
        raise HTTPException(400, f"Schedule {data.schedule_id} has already departed")

    if schedule.available_seats <= 0:
        raise HTTPException(400, f"No seats available on {schedule.train.name}"
                            f"({schedule.origin} -> {schedule.destination})")
    
    existing = db.query(Reservation).filter(and_(
        Reservation.passenger_id == data.passenger_id,
        Reservation.schedule_id == data.schedule_id,
        Reservation.status == ReservationStatus.CONFIRMED)).first()
    if existing:
        raise HTTPException(409, f"Passenger already booked (ref: {existing.booking_reference})")
    
    try:
        ref = _gen_ref()
        while db.query(Reservation).filter(Reservation.booking_reference == ref).first():
            ref = _gen_ref()
        
        reservation = Reservation(
            passenger_id=passenger.id, schedule_id=schedule.id,
            booking_reference=ref, status=ReservationStatus.CONFIRMED,
            price_paid=schedule.ticket_price, booked_by_user_id=user.id
        )
        db.add(reservation)
        schedule.available_seats -=1
        db.commit(); db.refresh(reservation)
    
    except IntegrityError:
        # The unique index on active bookings caught a duplicate that slipped
        # past the check above (two requests for the same passenger at once).
        db.rollback()
        raise HTTPException(409, "Passenger already has a booking on this schedule")
    except SQLAlchemyError as e:
        db.rollback()
        raise HTTPException(500, f"Booking failed: {e!s}")
    

    return BookingConfirmation(
        message="Ticket booked successfully!",
        booking_reference=ref, passenger_name=passenger.full_name,
        train_name=schedule.train.name, origin=schedule.origin,
        destination=schedule.destination, departure_date=str(schedule.departure_date),
        departure_time=str(schedule.departure_time), price_paid=schedule.ticket_price,
        remaining_seats=schedule.available_seats
    )


@router.get("/")
def list_reservation(
    page: int = Query(1, ge=1), per_page:int =Query(10, ge=1, le=100),
    status_filter: ReservationStatus | None = Query(None, alias="status"),
    passenger_id: int | None = None, schedule_id: int | None = None,
    db: Session = Depends(get_db), user=Depends(get_current_user)
):
    complete_past_reservations(db)
    q = db.query(Reservation).options(
        joinedload(Reservation.passenger),
        joinedload(Reservation.schedule).joinedload(Schedule.train)
    )
    if status_filter:
        q = q.filter(Reservation.status == status_filter)
    if passenger_id:
        q = q.filter(Reservation.passenger_id == passenger_id)
    if schedule_id:
        q = q.filter(Reservation.schedule_id == schedule_id)
    total = q.count()
    reservations = q.order_by(Reservation.booked_at.desc())\
                   .offset((page - 1) * per_page).limit(per_page).all()
    return {"total": total, "page": page, "per_page": per_page,
            "total_pages": math.ceil(total / per_page) if total > 0 else 1,
            "items": [_reservation_dict(r) for r in reservations]}


@router.get("/{reservation_id}")
def get_reservation(reservation_id: int , db:Session=Depends(get_db), user=Depends(get_current_user)):
    complete_past_reservations(db)
    r = db.query(Reservation).options(
        joinedload(Reservation.passenger),
        joinedload(Reservation.schedule).joinedload(Schedule.train)
    ).filter(Reservation.id == reservation_id).first()
    if not r:
        raise HTTPException(404, f"Reservation {reservation_id} not found")
    return _reservation_dict(r)


@router.get("/ref/{booking_reference}")
def get_by_reference(booking_reference:str, db: Session=Depends(get_db), user=Depends(get_current_user)):
    complete_past_reservations(db)
    r = db.query(Reservation).options(
        joinedload(Reservation.passenger),
        joinedload(Reservation.schedule).joinedload(Schedule.train)
    ).filter(Reservation.booking_reference == booking_reference).first()
    if not r:
        raise HTTPException(404, f"No reservation with reference '{booking_reference}' ")
    
    return _reservation_dict(r)


def _refund_percentage(departure_date: date) -> float:
    """Refund schedule (Sprint 3 - US-012):
    >=7 days before departure: 100%
    3-6 days: 75%
    1-2 days: 50%
    same day or past: 0%
    """
    today = date.today()
    days = (departure_date - today).days
    if days >= 7:
        return 1.0
    if days >= 3:
        return 0.75
    if days >= 1:
        return 0.5
    return 0.0


@router.delete("/{reservation_id}", response_model=CancellationResponse)
def cancel_reservation(reservation_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Cancel a reservation. Reallocates the seat and computes a refund."""
    complete_past_reservations(db)

    found = db.query(Reservation.schedule_id).filter(Reservation.id == reservation_id).first()
    if not found:
        raise HTTPException(404, f"Reservation {reservation_id} not found")

    # Lock the trip first and the booking second (the same order booking uses),
    # so two cancellations of one booking cannot both return the seat.
    db.query(Schedule).filter(Schedule.id == found.schedule_id).with_for_update().first()
    r = db.query(Reservation).filter(Reservation.id == reservation_id)\
          .with_for_update().populate_existing().first()
    if not r:
        raise HTTPException(404, f"Reservation {reservation_id} not found")
    if r.status == ReservationStatus.CANCELLED:
        raise HTTPException(409, f"Reservation {r.booking_reference} is already cancelled")
    if r.status == ReservationStatus.COMPLETED:
        raise HTTPException(409, f"Reservation {r.booking_reference} is for a completed trip and cannot be cancelled")

    try:
        pct = _refund_percentage(r.schedule.departure_date)
        refund = round(r.price_paid * pct, 2)

        r.status = ReservationStatus.CANCELLED
        r.cancelled_at = datetime.utcnow()
        # Seat reallocation - return the seat to the pool
        r.schedule.available_seats += 1

        db.commit(); db.refresh(r)
    except SQLAlchemyError as e:
        db.rollback()
        raise HTTPException(500, f"Cancellation failed: {e!s}")

    return CancellationResponse(
        message="Reservation cancelled. Seat returned to inventory.",
        booking_reference=r.booking_reference,
        refund_amount=refund,
        refund_percentage=pct,
        cancelled_at=r.cancelled_at.isoformat(),
        remaining_seats=r.schedule.available_seats,
    )
