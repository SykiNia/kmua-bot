import datetime
import random
from collections.abc import Sequence

import sqlalchemy
import sqlalchemy.orm
from sqlalchemy.ext.asyncio import AsyncSession

from kmua.config import app_config, runtime_config
from kmua.database import pagination
from kmua.database.db import with_session, with_tx
from kmua.database.models import ChatData, Quote, QuoteVote, UserChatAssociation, UserData


def _build_text_search_condition(query: str) -> sqlalchemy.ColumnElement[bool]:
    """
    根据数据库类型和配置构建文本搜索条件。

    对于 PostgreSQL:
    - 如果启用了 PGroonga (pg_pgroonga=true)，使用 &@~ 操作符进行全文搜索
    - 否则使用 pg_trgm 的 ilike

    对于其他数据库:
    - 使用标准的 ilike
    """
    if runtime_config.db_is_postgres and app_config.pg_pgroonga:
        # PGroonga 全文搜索操作符 &@~
        return Quote.text.op("&@~")(query)
    else:
        # 标准 ILIKE 查询（SQLite, MySQL, PostgreSQL with pg_trgm）
        return Quote.text.ilike(f"%{query}%")


@with_session
async def count_quotes(
    session: AsyncSession | None = None,
) -> int:
    assert session is not None

    stmt = sqlalchemy.select(sqlalchemy.func.count()).select_from(Quote)
    result = await session.execute(stmt)
    return result.scalar_one() or 0


@with_session
async def get_quote_by_link(
    link: str, session: AsyncSession | None = None
) -> Quote | None:
    assert session is not None

    return await session.get(Quote, link)


@with_tx
async def add_quote(
    chat: ChatData,
    user: UserData,
    qer: UserData,
    link: str,
    message_id: int,
    text: str | None = None,
    img: str | None = None,
    file_unique_id: str | None = None,
    delivery: str = "photo",
    payload: dict | None = None,
    authors: list | None = None,
    message_count: int | None = None,
    has_voice: bool = False,
    has_media: bool = False,
    source: dict | None = None,
    rate_enabled: bool = False,
    forgotten_at=None,
    session: AsyncSession | None = None,
) -> Quote:
    assert session is not None

    quote = await session.get(Quote, link)
    if quote is None:
        quote = Quote(
            link=link,
            chat_id=chat.id,
            user_id=user.id,
            message_id=message_id,
            qer_id=qer.id,
        )
        session.add(quote)
    if quote.local_id is None:
        local_max = (
            await session.execute(
                sqlalchemy.select(sqlalchemy.func.max(Quote.local_id)).where(
                    Quote.chat_id == chat.id
                )
            )
        ).scalar_one_or_none()
        quote.local_id = int(local_max or 0) + 1
    if quote.global_id is None:
        global_max = (
            await session.execute(
                sqlalchemy.select(sqlalchemy.func.max(Quote.global_id))
            )
        ).scalar_one_or_none()
        quote.global_id = int(global_max or 0) + 1
    quote.message_id = message_id
    quote.qer_id = qer.id
    quote.text = text
    if img is not None:
        quote.img = img
    quote.file_unique_id = file_unique_id
    quote.delivery = delivery
    quote.payload = payload
    quote.authors = authors
    quote.message_count = message_count
    quote.has_voice = has_voice
    quote.has_media = has_media
    quote.source = source
    quote.rate_enabled = rate_enabled
    quote.forgotten_at = forgotten_at
    await session.flush()
    return quote


@with_session
async def get_chat_random_quote(
    chat_id: int, with_text: bool = False, session: AsyncSession | None = None
) -> Quote | None:
    assert session is not None

    conditions: list = [Quote.chat_id == chat_id]
    if with_text:
        conditions.append(Quote.text.is_not(None))

    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(*conditions)
        )
    ).scalar_one()
    if total <= 0:
        return None

    offset = random.randrange(total)
    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .offset(offset)
        .limit(1)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


@with_tx
async def delete_quote(link: str, session: AsyncSession | None = None) -> None:
    assert session is not None

    quote = await session.get(Quote, link)
    await session.delete(quote)


@with_session
async def take_quotes_user_can_see(
    user_id: int,
    query: str = "",
    limit: int = 50,
    session: AsyncSession | None = None,
) -> Sequence[Quote]:
    assert session is not None

    conditions = [
        Quote.text.is_not(None),
        sqlalchemy.or_(
            Quote.chat_id.in_(
                sqlalchemy.select(UserChatAssociation.chat_id).where(
                    UserChatAssociation.user_id == user_id
                )
            ),
            Quote.user_id == user_id,
            Quote.qer_id == user_id,
        ),
    ]

    if query:
        conditions.append(_build_text_search_condition(query))

    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(sqlalchemy.func.random())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return result.scalars().all()


@with_session
async def get_user_quote_count(
    user_id: int, session: AsyncSession | None = None
) -> int:
    assert session is not None

    stmt = sqlalchemy.select(sqlalchemy.func.count()).where(Quote.user_id == user_id)
    result = await session.execute(stmt)
    return result.scalar_one()


@with_session
async def get_user_quotes_page(
    user_id: int, page: int, page_size: int, session: AsyncSession | None = None
) -> Sequence[Quote]:
    assert session is not None

    stmt = (
        sqlalchemy.select(Quote)
        .where(Quote.user_id == user_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result = await session.execute(stmt)
    return result.scalars().all()


@with_session
async def get_chat_quotes(
    chat_id: int,
    query: str = "",
    limit: int = 50,
    session: AsyncSession | None = None,
) -> Sequence[Quote]:
    assert session is not None

    conditions = [
        Quote.text.is_not(other=None),
        Quote.chat_id == chat_id,
    ]

    if query:
        conditions.append(_build_text_search_condition(query))

    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(sqlalchemy.func.random())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return result.scalars().all()


@with_session
async def get_user_quotes_paged(
    user_id: int,
    page: int = 1,
    size: int = pagination.DEFAULT_PAGE_SIZE,
    session: AsyncSession | None = None,
) -> pagination.Page[Quote]:
    """Page through a user's quotes, newest first.

    `get_user_quotes_page` exists for the inline keyboard flow but returns no
    total and has no deterministic order, neither of which works for a pager.
    """
    assert session is not None

    page, size = pagination.normalize_page(page, size)
    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(Quote.user_id == user_id)
        )
    ).scalar() or 0

    stmt = (
        sqlalchemy.select(Quote)
        .where(Quote.user_id == user_id)
        .order_by(Quote.created_at.desc(), Quote.link)
        .offset(pagination.offset_for(page, size))
        .limit(size)
    )
    items = (await session.execute(stmt)).scalars().all()
    return pagination.Page(items=items, total=total, page=page, size=size)


@with_session
async def get_chat_quotes_paged(
    chat_id: int,
    page: int = 1,
    size: int = pagination.DEFAULT_PAGE_SIZE,
    query: str = "",
    session: AsyncSession | None = None,
) -> pagination.Page[Quote]:
    """Page through a chat's quotes, newest first, with optional text search."""
    assert session is not None

    page, size = pagination.normalize_page(page, size)
    conditions: list[sqlalchemy.ColumnElement[bool]] = [Quote.chat_id == chat_id]
    query = query.strip()
    if query:
        conditions.append(_build_text_search_condition(query))

    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(*conditions)
        )
    ).scalar() or 0

    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(Quote.created_at.desc(), Quote.link)
        .offset(pagination.offset_for(page, size))
        .limit(size)
    )
    items = (await session.execute(stmt)).scalars().all()
    return pagination.Page(items=items, total=total, page=page, size=size)


@with_session
async def count_chat_quotes(chat_id: int, session: AsyncSession | None = None) -> int:
    assert session is not None

    stmt = (
        sqlalchemy.select(sqlalchemy.func.count())
        .select_from(Quote)
        .where(Quote.chat_id == chat_id)
    )
    return (await session.execute(stmt)).scalar() or 0

@with_session
async def get_quote_by_global_id(
    global_id: int, session: AsyncSession | None = None
) -> Quote | None:
    assert session is not None

    stmt = sqlalchemy.select(Quote).where(Quote.global_id == global_id).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


@with_session
async def get_quote_by_file_unique_id(
    file_unique_id: str, session: AsyncSession | None = None
) -> Quote | None:
    assert session is not None

    stmt = (
        sqlalchemy.select(Quote)
        .where(Quote.file_unique_id == file_unique_id)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


@with_session
async def get_chat_random_top_quote(
    chat_id: int, session: AsyncSession | None = None
) -> Quote | None:
    """A random positively-rated quote from the chat (quote-bot /qrand)."""
    assert session is not None

    conditions = [
        Quote.chat_id == chat_id,
        Quote.rate_score > 0,
        Quote.img.is_not(None),
        Quote.forgotten_at.is_(None),
    ]
    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(*conditions)
        )
    ).scalar_one()
    if total <= 0:
        return None
    offset = random.randrange(total)
    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(Quote.rate_score.desc(), Quote.created_at.desc(), Quote.link)
        .offset(offset)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


def _quote_search_condition(query: str) -> sqlalchemy.ColumnElement[bool]:
    words = [w for w in query.strip().split() if w]
    if not words:
        return sqlalchemy.true()
    return sqlalchemy.and_(
        *[
            sqlalchemy.or_(
                Quote.text.ilike(f"%{word}%"),
                sqlalchemy.cast(Quote.payload, sqlalchemy.String).ilike(f"%{word}%"),
                sqlalchemy.cast(Quote.authors, sqlalchemy.String).ilike(f"%{word}%"),
            )
            for word in words
        ]
    )


@with_session
async def get_chat_top_quotes_paged(
    chat_id: int,
    page: int = 1,
    size: int = pagination.DEFAULT_PAGE_SIZE,
    query: str = "",
    session: AsyncSession | None = None,
) -> pagination.Page[Quote]:
    """Page through a chat's top-rated quotes, best score first."""
    assert session is not None

    page, size = pagination.normalize_page(page, size)
    conditions: list[sqlalchemy.ColumnElement[bool]] = [
        Quote.chat_id == chat_id,
        Quote.rate_score > 0,
        Quote.img.is_not(None),
        Quote.forgotten_at.is_(None),
    ]
    if query.strip():
        conditions.append(_quote_search_condition(query))
    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(*conditions)
        )
    ).scalar() or 0
    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(Quote.rate_score.desc(), Quote.created_at.desc(), Quote.link)
        .offset(pagination.offset_for(page, size))
        .limit(size)
    )
    items = (await session.execute(stmt)).scalars().all()
    return pagination.Page(items=items, total=total, page=page, size=size)


@with_session
async def get_chat_all_quotes_paged(
    chat_id: int,
    page: int = 1,
    size: int = pagination.DEFAULT_PAGE_SIZE,
    query: str = "",
    session: AsyncSession | None = None,
) -> pagination.Page[Quote]:
    """Page through every saved sticker quote in a chat (for /qfind)."""
    assert session is not None

    page, size = pagination.normalize_page(page, size)
    conditions: list[sqlalchemy.ColumnElement[bool]] = [
        Quote.chat_id == chat_id,
        Quote.img.is_not(None),
        Quote.forgotten_at.is_(None),
    ]
    if query.strip():
        conditions.append(_quote_search_condition(query))
    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Quote)
            .where(*conditions)
        )
    ).scalar() or 0
    stmt = (
        sqlalchemy.select(Quote)
        .options(sqlalchemy.orm.selectinload(Quote.user))
        .where(*conditions)
        .order_by(Quote.rate_score.desc(), Quote.created_at.desc(), Quote.link)
        .offset(pagination.offset_for(page, size))
        .limit(size)
    )
    items = (await session.execute(stmt)).scalars().all()
    return pagination.Page(items=items, total=total, page=page, size=size)


@with_session
async def get_user_liked_quotes_paged(
    user_id: int,
    page: int = 1,
    size: int = pagination.DEFAULT_PAGE_SIZE,
    query: str = "",
    session: AsyncSession | None = None,
) -> pagination.Page[Quote]:
    """Page through quotes the user up-voted (inline liked list)."""
    assert session is not None

    page, size = pagination.normalize_page(page, size)
    conditions: list[sqlalchemy.ColumnElement[bool]] = [
        Quote.img.is_not(None),
        Quote.forgotten_at.is_(None),
    ]
    if query.strip():
        conditions.append(_quote_search_condition(query))
    base = (
        sqlalchemy.select(Quote)
        .join(QuoteVote, QuoteVote.quote_link == Quote.link)
        .where(
            QuoteVote.user_id == user_id,
            QuoteVote.value == 1,
            *conditions,
        )
    )
    total = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.count()).select_from(base.subquery())
        )
    ).scalar() or 0
    stmt = (
        base.options(sqlalchemy.orm.selectinload(Quote.user))
        .order_by(Quote.rate_score.desc(), Quote.created_at.desc(), Quote.link)
        .offset(pagination.offset_for(page, size))
        .limit(size)
    )
    items = (await session.execute(stmt)).scalars().all()
    return pagination.Page(items=items, total=total, page=page, size=size)


@with_session
async def get_quote_vote_counts(
    quote_link: str, session: AsyncSession | None = None
) -> tuple[int, int]:
    assert session is not None

    rows = (
        await session.execute(
            sqlalchemy.select(QuoteVote.value, sqlalchemy.func.count())
            .where(QuoteVote.quote_link == quote_link)
            .group_by(QuoteVote.value)
        )
    ).all()
    counts = {value: count for value, count in rows}
    return int(counts.get(1, 0)), int(counts.get(-1, 0))


@with_tx
async def toggle_quote_vote(
    quote_link: str,
    user_id: int,
    value: int,
    session: AsyncSession | None = None,
) -> tuple[Quote, int, int, int] | None:
    """Toggle one user's vote; returns (quote, up, down, new_value)."""
    assert session is not None

    quote = await session.get(Quote, quote_link)
    if quote is None:
        return None
    vote = await session.get(
        QuoteVote, {"quote_link": quote_link, "user_id": user_id}
    )
    old_value = vote.value if vote is not None else 0
    new_value = 0 if old_value == value else value
    if new_value == 0:
        if vote is not None:
            await session.delete(vote)
    elif vote is not None:
        vote.value = new_value
    else:
        session.add(
            QuoteVote(quote_link=quote_link, user_id=user_id, value=new_value)
        )
    await session.flush()
    up, down = await get_quote_vote_counts(quote_link, session=session)
    quote.rate_score = up - down
    await session.flush()
    return quote, up, down, new_value


@with_tx
async def forget_quote(
    quote_link: str, session: AsyncSession | None = None
) -> Quote | None:
    """Strip archived text/authors (quote-bot /qforget)."""
    assert session is not None

    quote = await session.get(Quote, quote_link)
    if quote is None:
        return None
    quote.payload = None
    quote.authors = None
    quote.source = None
    quote.has_voice = False
    quote.has_media = False
    quote.forgotten_at = datetime.datetime.now(datetime.timezone.utc)
    await session.flush()
    return quote


@with_tx
async def delete_quote_by_file_unique_id(
    file_unique_id: str, session: AsyncSession | None = None
) -> bool:
    assert session is not None

    stmt = sqlalchemy.select(Quote).where(Quote.file_unique_id == file_unique_id)
    quote = (await session.execute(stmt)).scalar_one_or_none()
    if quote is None:
        return False
    await session.delete(quote)
    return True


@with_session
async def get_quote_by_local_id(
    chat_id: int, local_id: int, session: AsyncSession | None = None
) -> Quote | None:
    assert session is not None

    stmt = (
        sqlalchemy.select(Quote)
        .where(Quote.chat_id == chat_id, Quote.local_id == local_id)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


@with_session
async def get_next_quote_local_id(
    chat_id: int, session: AsyncSession | None = None
) -> int:
    assert session is not None

    current = (
        await session.execute(
            sqlalchemy.select(sqlalchemy.func.max(Quote.local_id)).where(
                Quote.chat_id == chat_id
            )
        )
    ).scalar_one_or_none()
    return int(current or 0) + 1
