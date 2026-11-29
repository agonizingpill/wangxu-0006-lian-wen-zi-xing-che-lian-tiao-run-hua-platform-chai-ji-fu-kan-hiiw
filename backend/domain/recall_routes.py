"""Foreman recall endpoints: revoke a standard-sample batch and deliver the tally."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.bench_policy import Code
from domain.recall import RecallRequest, deliver_order, get_order, list_orders, recall_batch

router = APIRouter(tags=["标样召回"])


@router.post("/reference-batches/{batch_code}/recall", status_code=201)
def revoke_batch(batch_code: Code, body: RecallRequest, actor=Depends(allow("admin"))):
    # 撤销批号与冻谱、冻跑次在同一事务提交；重试回到原召回单，不新增单。
    with transaction() as conn:
        return recall_batch(conn, body, batch_code, actor["username"])


@router.get("/recalls")
def recall_orders(_actor=Depends(allow())):
    with transaction() as conn:
        return list_orders(conn)


@router.get("/recalls/{order_id}")
def recall_detail(order_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return get_order(conn, order_id)


@router.post("/recalls/{order_id}/deliver", status_code=200)
def recall_delivery(order_id: int, actor=Depends(allow("admin"))):
    # 点齐受影响跑次和袋号后，才把召回结果交检修。
    with transaction() as conn:
        return deliver_order(conn, order_id, actor["username"])
