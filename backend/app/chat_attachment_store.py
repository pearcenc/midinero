"""One storage path for user uploads and reviewed captured files."""

import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import repositories as repo
from app import sandbox
from app.chat_uploads import (
    SNIFF_BYTES,
    clean_upload_name,
    detect_importable,
    sniff_media_type,
)
from app.models import ChatMessage, ChatRole, ChatUpload


async def store_attachment(
    session: AsyncSession,
    host: sandbox.LocalSandbox,
    *,
    session_id: int,
    original_name: str,
    data: bytes,
    max_file_bytes: int,
    taken: set[str],
    receipt: str | None = None,
    turn_id: int | None = None,
) -> ChatUpload:
    name = clean_upload_name(original_name, taken)
    while host.upload_file(name).exists():
        taken.add(name)
        name = clean_upload_name(original_name, taken)
    await host.store_upload(name, data, max_file_bytes=max_file_bytes)
    try:
        head = data[:SNIFF_BYTES]
        upload = await repo.create_chat_upload(
            session,
            session_id=session_id,
            name=name,
            media_type=sniff_media_type(head, name),
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            importable=detect_importable(head),
        )
        if receipt is not None:
            upload.capture_receipt = receipt
            upload.message_id = (
                await session.scalars(
                    select(ChatMessage.id).where(
                        ChatMessage.turn_id == turn_id,
                        ChatMessage.session_id == session_id,
                        ChatMessage.role == ChatRole.USER,
                    )
                )
            ).one()
        return upload
    except BaseException:
        await host.remove_upload(name)
        raise


async def captured_attachment(
    session: AsyncSession,
    receipt: str,
    *,
    session_id: int | None = None,
) -> ChatUpload | None:
    query = select(ChatUpload).where(ChatUpload.capture_receipt == receipt)
    if session_id is not None:
        query = query.where(ChatUpload.session_id == session_id)
    return (await session.scalars(query)).one_or_none()
