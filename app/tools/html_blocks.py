"""Tools that let the agent create, update, list and read HTML blocks.

These tools need the calling chat, so the module exports ``build_tools(ctx)``
instead of a static ``TOOLS`` list. See ``specs/html-blocks/spec.md``.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypedDict, TypeVar

from claude_agent_sdk import SdkMcpTool
from claude_agent_sdk import tool as sdk_tool
from pydantic import BaseModel, Field, ValidationError

from app import blocks, sqlite_dal
from app.blocks import BlockLimitError, BlockRow
from app.tools._context import ToolContext

A = TypeVar("A", bound=BaseModel)

NOT_VISIBLE_MESSAGE = "Not visible to this chat. Ask the user to press Allow."

_HTML_RULES = (
    "The page runs in a sandbox with no network: inline every script, style, image and font. "
    "fetch, XHR, WebSocket, remote URLs, forms that submit, popups and top navigation "
    "are all blocked. Storage and cookies are unavailable. "
    f"HTML up to {blocks.MAX_HTML_BYTES // 1024} KB; title up to {blocks.MAX_TITLE_CHARS} chars."
)


# ---------------------------------------------------------------------------
# Result shapes (serialised as JSON text)
# ---------------------------------------------------------------------------


class BlockRef(TypedDict):
    id: str
    version: int
    title: str
    url: str


class BlockCreated(TypedDict):
    mop_block: BlockRef


class BlockRequestRef(TypedDict):
    id: str
    title: str


class BlockRequest(TypedDict):
    mop_block_request: BlockRequestRef
    message: str


class BlockListItem(TypedDict):
    id: str
    title: str
    version: int
    starred: bool
    own: bool
    visible: bool
    created_at: str
    updated_at: str


class BlockList(TypedDict):
    blocks: list[BlockListItem]


class BlockRead(TypedDict):
    id: str
    title: str
    version: int
    html: str


class ToolError(TypedDict):
    error: str


def _result(payload: Mapping[str, object], *, is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "is_error": is_error}


def _error(message: str) -> dict[str, Any]:
    return _result(ToolError(error=message), is_error=True)


def _block_created(block: BlockRow) -> BlockCreated:
    return BlockCreated(
        mop_block=BlockRef(
            id=block.id,
            version=block.version,
            title=block.title,
            url=blocks.version_url(block.id, block.version),
        )
    )


def _validation_message(exc: ValidationError) -> str:
    parts = [
        f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}"
        for err in exc.errors()
    ]
    return "invalid arguments: " + "; ".join(parts)


def _block_tool(
    name: str,
    description: str,
    args_model: type[A],
    handler: Callable[[A], Awaitable[dict[str, Any]]],
) -> SdkMcpTool[Any]:
    """Wrap a handler so bad arguments and broken limits come back as tool errors."""

    @sdk_tool(name, description, args_model.model_json_schema())
    async def wrapped(raw_args: dict[str, Any]) -> dict[str, Any]:
        try:
            args = args_model.model_validate(raw_args)
            return await handler(args)
        except ValidationError as exc:
            return _error(_validation_message(exc))
        except BlockLimitError as exc:
            return _error(str(exc))

    return wrapped


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------


class CreateArgs(BaseModel):
    title: str = Field(description="Short human-readable title.")
    html: str = Field(description="A complete, self-contained HTML document.")


class UpdateArgs(BaseModel):
    block_id: str = Field(description="The 12-character id of the block.")
    html: str = Field(description="The full new HTML document. It replaces the old one.")
    title: str | None = Field(default=None, description="New title. Omit to keep the old one.")


class ListArgs(BaseModel):
    pass


class ReadArgs(BaseModel):
    block_id: str = Field(description="The 12-character id of the block.")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def build_tools(ctx: ToolContext) -> list[SdkMcpTool[Any]]:
    """The four block tools, bound to the calling chat."""

    async def backup(block: BlockRow, html: str) -> None:
        # write_backup logs its own failures; a failed backup never fails the call.
        await asyncio.to_thread(
            blocks.write_backup, ctx.blocks_backup_dir, block, block.version, html
        )

    async def create(args: CreateArgs) -> dict[str, Any]:
        block = await sqlite_dal.create_block(
            ctx.db_path, session_id=ctx.session_id, title=args.title, html=args.html
        )
        await backup(block, args.html)
        return _result(_block_created(block))

    async def update(args: UpdateArgs) -> dict[str, Any]:
        block_id = blocks.check_block_id(args.block_id)
        blocks.check_html(args.html)
        if args.title is not None:
            blocks.check_title(args.title)
        block = await sqlite_dal.get_block(ctx.db_path, block_id)
        if block is None:
            return _error(f"no block with id {block_id}")
        if not await sqlite_dal.block_visible_to(ctx.db_path, ctx.session_id, block):
            return _error(
                f"block {block_id} is not visible to this chat; "
                "call read_html_block to ask the user for access"
            )
        updated = await sqlite_dal.add_block_version(
            ctx.db_path, block_id, html=args.html, title=args.title
        )
        if updated is None:
            return _error(f"no block with id {block_id}")
        await backup(updated, args.html)
        return _result(_block_created(updated))

    async def list_blocks(_args: ListArgs) -> dict[str, Any]:
        rows = await sqlite_dal.list_blocks(ctx.db_path)
        granted = await sqlite_dal.granted_block_ids(ctx.db_path, ctx.session_id)
        recent = {b.id for b in rows[: blocks.RECENT_BLOCKS_LIMIT]}
        items: list[BlockListItem] = []
        for b in rows:
            visible = blocks.is_visible(b, ctx.session_id, b.id in granted)
            if not (visible or b.starred or b.id in recent):
                continue
            items.append(
                BlockListItem(
                    id=b.id,
                    title=b.title,
                    version=b.version,
                    starred=b.starred,
                    own=b.session_id == ctx.session_id,
                    visible=visible,
                    created_at=b.created_at,
                    updated_at=b.updated_at,
                )
            )
        return _result(BlockList(blocks=items))

    async def read(args: ReadArgs) -> dict[str, Any]:
        block_id = blocks.check_block_id(args.block_id)
        block = await sqlite_dal.get_block(ctx.db_path, block_id)
        if block is None:
            return _error(f"no block with id {block_id}")
        if not await sqlite_dal.block_visible_to(ctx.db_path, ctx.session_id, block):
            return _result(
                BlockRequest(
                    mop_block_request=BlockRequestRef(id=block.id, title=block.title),
                    message=NOT_VISIBLE_MESSAGE,
                )
            )
        html = await sqlite_dal.get_block_html(ctx.db_path, block_id)
        if html is None:
            return _error(f"block {block_id} has no versions")
        return _result(BlockRead(id=block.id, title=block.title, version=block.version, html=html))

    return [
        _block_tool(
            "create_html_block",
            "Create an HTML block: a self-contained page shown live in this chat, "
            "with a permalink. Returns its id and version. " + _HTML_RULES,
            CreateArgs,
            create,
        ),
        _block_tool(
            "update_html_block",
            "Replace a block's HTML with a new version. Old versions stay reachable. "
            "Only for blocks this chat created or was allowed to see. " + _HTML_RULES,
            UpdateArgs,
            update,
        ),
        _block_tool(
            "list_html_blocks",
            "List HTML blocks: this chat's, ones it may see, and other recent or starred ones. "
            "Metadata only; 'visible' says whether this chat may read or update it.",
            ListArgs,
            list_blocks,
        ),
        _block_tool(
            "read_html_block",
            "Read the latest HTML of a block. For another chat's block without access, "
            "returns an access request; the user then decides whether to allow it.",
            ReadArgs,
            read,
        ),
    ]
