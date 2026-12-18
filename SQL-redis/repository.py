import json
import logging
import random
from typing import Protocol

import redis.asyncio as redis
from redis.exceptions import RedisError
from sqlalchemy import Integer, String, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logger = logging.getLogger(__name__)


# 1. SQLAlchemy 2.0 model
class Base(DeclarativeBase):
    pass


class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    role: Mapped[str]


# 2. Repository interface (Protocol for static duck typing)
class UserRepositoryProtocol(Protocol):
    async def get_by_id(self, user_id: int) -> dict | None: ...

    async def update_role(self, user_id: int, new_role: str) -> None: ...


# 3. PostgreSQL repository (SQL only)
class PostgresUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: int) -> dict | None:
        stmt = select(UserModel).where(UserModel.id == user_id)
        result = await self.session.execute(stmt)
        user = result.scalar_one_or_none()

        if not user:
            return None
        # Return a plain dictionary independent of the ORM session.
        return {"id": user.id, "name": user.name, "role": user.role}

    async def update_role(self, user_id: int, new_role: str) -> None:
        stmt = update(UserModel).where(UserModel.id == user_id).values(role=new_role)
        await self.session.execute(stmt)
        await self.session.commit()


# 4. Caching repository that wraps the PostgreSQL repository without modifying it
class CachedUserRepository:
    def __init__(
        self, repo_db: UserRepositoryProtocol, redis_client: redis.Redis
    ) -> None:
        self.repo_db = repo_db
        self.redis = redis_client

    async def get_by_id(self, user_id: int) -> dict | None:
        key = f"user:{user_id}"

        try:
            cached = await self.redis.get(key)
            if cached is not None:
                return None if cached == "NULL" else json.loads(cached)
        except redis.RedisError:
            # Fall back to PostgreSQL if Redis is unavailable.
            pass

        # On a cache miss, delegate to the PostgreSQL repository.
        user = await self.repo_db.get_by_id(user_id)

        try:
            if user is None:
                await self.redis.set(key, "NULL", ex=30)
            else:
                ttl = 300 + random.randint(0, 30)
                await self.redis.set(key, json.dumps(user), ex=ttl)
        except redis.RedisError:
            pass

        return user

    async def update_role(self, user_id: int, new_role: str) -> None:
        # 1. Write to PostgreSQL first as the source of truth.
        await self.repo_db.update_role(user_id, new_role)

        # 2. Invalidate the Redis cache entry.
        try:
            await self.redis.delete(f"user:{user_id}")
        except redis.RedisError:
            pass


# Keep product schema creation independent of the user repository.
class ProductBase(DeclarativeBase):
    # No additional implementation is required.
    pass


# This model maps to the existing product table.
class Product(ProductBase):
    __tablename__ = "products"

    # The database can generate the numeric primary key.
    id: Mapped[int] = mapped_column(primary_key=True)
    # PostgreSQL enforces VARCHAR(50). The API also validates input before INSERT.
    name: Mapped[str] = mapped_column(String(50))
    # Store available stock as an integer.
    stock: Mapped[int] = mapped_column(Integer)


CACHE_TTL = 300
LIST_KEY = "products:all"


class ProductRepository:
    def __init__(self, session: AsyncSession, cache: redis.Redis):
        self.session = session
        self.cache = cache

    @staticmethod
    def _serialize(product: Product) -> dict:
        return {"id": product.id, "name": product.name, "stock": product.stock}

    async def create(self, name: str, stock: int) -> dict:
        product = Product(name=name, stock=stock)
        self.session.add(product)
        await self.session.flush()
        self.session.info["changed_product"] = product.id
        return self._serialize(product)

    async def list_all(self):
        async def fetch():
            rows = await self.session.scalars(select(Product).order_by(Product.id))
            return [self._serialize(product) for product in rows.all()]

        return await self._cached_read(LIST_KEY, fetch)

    async def get_by_id(self, product_id: int):
        async def fetch():
            product = await self.session.get(Product, product_id)
            return self._serialize(product) if product is not None else None

        return await self._cached_read(f"product:{product_id}", fetch)

    async def deduct_stock(self, product_id: int, quantity: int) -> int | None:
        # Always lock the current PostgreSQL row when checking inventory.
        stmt = select(Product).where(Product.id == product_id).with_for_update()
        product = (await self.session.execute(stmt)).scalar_one_or_none()
        if product is None or quantity <= 0 or product.stock < quantity:
            return None
        product.stock -= quantity
        self.session.info["changed_product"] = product.id
        return product.stock

    async def invalidate_after_commit(self):
        product_id = self.session.info.pop("changed_product", None)
        if product_id is not None:
            try:
                await self.cache.delete(LIST_KEY, f"product:{product_id}")
            except RedisError:
                logger.warning("Cache invalidation failed after commit", exc_info=True)

    async def _cached_read(self, key, fetch):
        try:
            value = await self.cache.get(key)
            if value is not None:
                return json.loads(value), "HIT"
        except RedisError, ValueError:
            logger.warning("Cache read failed for %s", key, exc_info=True)
            return await fetch(), "BYPASS"

        result = await fetch()
        if result is not None:
            try:
                await self.cache.set(key, json.dumps(result), ex=CACHE_TTL)
            except RedisError:
                logger.warning("Cache write failed for %s", key, exc_info=True)
                return result, "BYPASS"
        return result, "MISS"
