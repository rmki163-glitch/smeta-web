"""
Сервис для работы с согласованиями смет
"""

from typing import List
from sqlalchemy.orm import Session

from app.models import SmetaApproval


def get_approvals(db: Session, smeta_id: int) -> List[SmetaApproval]:
    """Возвращает все согласования для указанной сметы (от новых к старым)"""
    return (
        db.query(SmetaApproval)
        .filter(SmetaApproval.smeta_id == smeta_id)
        .order_by(SmetaApproval.id.desc())
        .all()
    )


def create_approval(
    db: Session,
    smeta_id: int,
    approval_number: str,
    received_date=None,
    approved_date=None,
) -> SmetaApproval:
    """Создает новую запись согласования"""
    approval = SmetaApproval(
        smeta_id=smeta_id,
        approval_number=approval_number,
        received_date=received_date,
        approved_date=approved_date,
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return approval


def update_approval(
    db: Session,
    approval_id: int,
    approval_number: str,
    received_date=None,
    approved_date=None,
):
    """Обновляет существующую запись согласования"""
    approval = db.query(SmetaApproval).get(approval_id)
    if approval:
        approval.approval_number = approval_number
        approval.received_date = received_date
        approval.approved_date = approved_date
        db.commit()
    return approval


def delete_approval(db: Session, approval_id: int) -> bool:
    """Удаляет запись согласования"""
    approval = db.query(SmetaApproval).get(approval_id)
    if approval:
        db.delete(approval)
        db.commit()
        return True
    return False
