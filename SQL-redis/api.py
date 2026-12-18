import json
import os

# Wrap FastAPI startup and shutdown in an async context manager.
from contextlib import asynccontextmanager

from dotenv import load_dotenv

# Depends injects dependencies.
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

# SQLAlchemy components for async engines and sessions.
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from repository import ProductBase, ProductRepository

# 1. DATABASE CONFIGURATION
# Read DATABASE_URL from the environment or .env (see .env.example).
load_dotenv()
cache = Redis.from_url(
    os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
    socket_connect_timeout=0.3,
    socket_timeout=0.3,
    retry=Retry(NoBackoff(), 0),
)
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "Set DATABASE_URL, for example "
        "'postgresql+asyncpg://user:password@localhost:5432/store'"
    )
# Create the engine that manages database connections.
# echo=False keeps SQL statements out of the console.
if os.getenv("POSTGRES_PORT"):
    from sqlalchemy.engine import make_url

    DATABASE_URL = make_url(DATABASE_URL).set(port=int(os.environ["POSTGRES_PORT"]))
engine = create_async_engine(DATABASE_URL, echo=True)

# Each session provides a working context for a transaction.
AsyncSessionLocal = async_sessionmaker(
    # Use the specified engine and session class.
    # expire_on_commit=False keeps loaded values available after commit.
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# 2. REQUEST MODEL
# Request body for creating a product.
class ProductCreate(BaseModel):
    # FastAPI rejects names longer than 50 characters with HTTP 422 before INSERT.
    # PostgreSQL also enforces the model's VARCHAR(50) limit.
    name: str = Field(min_length=1, max_length=50)
    stock: int = Field(ge=0)


# 3. SCHEMA SETUP AT STARTUP
# FastAPI creates missing tables before accepting requests.
# At yield, the app starts serving requests.
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Open a connection to create any missing tables declared in the metadata.
    async with engine.begin() as conn:
        # run_sync adapts this synchronous SQLAlchemy operation to the async engine.
        # Production deployments typically use migrations for schema changes.
        await conn.run_sync(ProductBase.metadata.create_all)

    # Hand control to FastAPI. Execution resumes after yield at shutdown.
    try:
        yield
    finally:
        await cache.aclose()
        await engine.dispose()


# Create the FastAPI app with the lifespan handler above.
app = FastAPI(lifespan=lifespan)


# 4. SESSION AND TRANSACTION PER REQUEST
# ACID stands for atomicity, consistency, isolation and durability.
# SQLAlchemy manages commit and rollback. PostgreSQL enforces ACID properties.
# FastAPI calls this dependency for endpoints that use Depends(get_db).
async def get_db():
    # Log the start of session setup.
    print("1. [get_db] Opening session...")
    # Close the session even if an error occurs.
    async with AsyncSessionLocal() as session:
        # Log the start of the transaction.
        print("2. [get_db] Starting ACID transaction (BEGIN)...")
        # Atomicity means all writes from this endpoint commit together.
        # If the endpoint raises an exception, the transaction rolls back.
        # PostgreSQL manages visibility and concurrency across transactions.
        # The database configuration determines the isolation level.
        async with session.begin():
            # Pass the session to the endpoint and suspend execution until it finishes.
            print(
                "3. [get_db] Pausing at 'yield' and passing the session to the endpoint..."
            )
            yield session
            # Exiting session.begin() normally commits the transaction.
            # Durability means PostgreSQL persists committed changes.
            print("5. [get_db] Resuming after the endpoint -> Issuing COMMIT...")
        # Only invalidate after the transaction has committed successfully.
        await ProductRepository(session, cache).invalidate_after_commit()
    # Leaving the outer block closes the session and releases the connection.
    print("6. [get_db] Session closed and connection returned to the pool.\n")


# 5. HTTP ENDPOINTS
# Register POST /products to create a product.
@app.post("/products", status_code=201, summary="Create a product")
async def create_product(data: ProductCreate, db: AsyncSession = Depends(get_db)):
    return await ProductRepository(db, cache).create(data.name, data.stock)


# Register GET /products to list all products in ID order.
@app.get("/products", summary="List products")
async def list_products(db: AsyncSession = Depends(get_db)):
    content, status = await ProductRepository(db, cache).list_all()
    return Response(
        content=json.dumps(content, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"X-Cache": status},
    )


@app.get("/product/{product_id}", summary="Get a product")
async def get_product(
    product_id: int, response: Response, db: AsyncSession = Depends(get_db)
):
    product, status = await ProductRepository(db, cache).get_by_id(product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    response.headers["X-Cache"] = status
    return product


# Register POST /buy/{product_id} to deduct stock.
@app.post("/buy/{product_id}", summary="Buy units")
# The path supplies product_id and the query string supplies quantity (?quantity=2).
async def buy_product(
    product_id: int, quantity: int = Query(gt=0), db: AsyncSession = Depends(get_db)
):
    # Log the start of purchase processing.
    print("4. [endpoint] Processing purchase within the transaction...")
    remaining = await ProductRepository(db, cache).deduct_stock(product_id, quantity)
    if remaining is None:
        raise HTTPException(status_code=400, detail="Insufficient stock")
    return {"message": "Purchase successful", "remaining_stock": remaining}


"""
TEST THE ENDPOINTS WITH CURL (START THE APP FIRST)

# Create a product. The response includes the assigned ID.
curl -i -X POST http://127.0.0.1:8000/products \
  -H "Content-Type: application/json" \
  -d '{"name":"Mouse","stock":10}'

# List all products.
curl -i http://127.0.0.1:8000/products

# Look up a product by ID.
curl -i http://127.0.0.1:8000/product/1

# Buy two units of the product with ID 1.
curl -i -X POST "http://127.0.0.1:8000/buy/1?quantity=2"
"""
