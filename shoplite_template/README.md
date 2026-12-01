# ShopLite

A small demo shop API (FastAPI). Used as the production service in the Shoko demo.

## Endpoints
- `GET /products?page=&size=` — paginated catalog
- `GET /search?q=` — product search
- `POST /cart` — cart totals
- `POST /checkout` — charge via the payment provider
- `GET /orders?customer=` — order history

## Coupons
WELCOME10 and WINTER20.

## Run
`uvicorn shop:app --port 9101`
