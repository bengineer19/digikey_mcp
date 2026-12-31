# DigiKey MCP Server

A Model Context Protocol (MCP) server for DigiKey's Product Search API using FastMCP.

## Requirements

- Python 3.10+
- uv package manager
- DigiKey API credentials (CLIENT_ID and CLIENT_SECRET)

## Setup

### 1. Install dependencies
```bash
uv sync
```

### 2. Set up environment variables
Create a `.env` file in the project root:
```
CLIENT_ID=your_digikey_client_id
CLIENT_SECRET=your_digikey_client_secret
USE_SANDBOX=false
RAW_RESPONSES=false
```

- `USE_SANDBOX=true` uses DigiKey's sandbox environment for testing. Anything else (or leaving it out) uses production.
- `RAW_RESPONSES=true` makes every tool return DigiKey's unmodified JSON by default, as the original version of this server did. See [Response size](#response-size).

The OAuth token is fetched on the first tool call and renewed automatically before it expires.

### 3. Run the server
```bash
uv run python digikey_mcp_server.py
```

## Response size

DigiKey's responses are large: a 50-result keyword search is several hundred thousand characters, most of it filter metadata and repeated locale information. By default each tool returns a trimmed summary with the fields useful for choosing a part (part numbers, manufacturer, description, price, stock, packaging, status, datasheet and product links; plus parameters, price breaks and compliance in `product_details`).

To get the full response instead:
- pass `raw=True` to any tool for a single call, or
- set `RAW_RESPONSES=true` in `.env` to make it the default for every tool.

List tools (`search_manufacturers`, `search_categories`, `search_product_substitutions`) also take a `limit`; pass `null`/`None` to return every match.

## Available Tools

Every tool also accepts `raw` (see above).

### Search Methods
- `keyword_search(keywords, limit=5, offset=0, manufacturer_id=None, category_id=None, search_options=None, sort_field=None, sort_order="Ascending")` - Search products by keyword or part number. `limit` is 1-50 (DigiKey's maximum); use `offset` to page.
- `search_manufacturers(name=None, limit=50)` - Find manufacturer IDs by name; without a name, lists all manufacturers.
- `search_categories(name=None, limit=50)` - Find category IDs by name (matches anywhere in the category path, e.g. "ceramic capacitors"); without a name, lists the top-level categories.
- `search_product_substitutions(product_number, limit=10, in_stock_only=False)` - DigiKey's listed substitutes for a part.

### Product Details
- `product_details(product_number, manufacturer_id=None, customer_id="0")` - Full product information, including parameters and price breaks.
- `get_category_by_id(category_id)` - A category and its subcategories.
- `get_product_media(product_number)` - Datasheet, image, CAD model and video links.
- `get_product_pricing(product_number, requested_quantity=1, manufacturer_id=None, customer_id="0")` - The ways to buy a quantity of a part (cut tape, reel, etc.) with total prices.
- `get_digi_reel_pricing(product_number, requested_quantity, customer_id="0")` - Digi-Reel pricing; `product_number` must be the Digi-Reel DigiKey number (usually ending in `-6-ND`).

Part numbers may contain `/` or `#` (e.g. `LP5907MFX-3.3/NOPB`, `LT3042EMSE#PBF`); they are URL-encoded automatically.

### Sort Options for keyword_search
Available sort fields:
- `Packaging` - Sort by packaging type
- `ProductStatus` - Sort by product status
- `DigiKeyProductNumber` - Sort by DigiKey part number
- `ManufacturerProductNumber` - Sort by manufacturer part number
- `Manufacturer` - Sort by manufacturer name
- `MinimumQuantity` - Sort by minimum order quantity
- `QuantityAvailable` - Sort by available quantity
- `Price` - Sort by price
- `Supplier` - Sort by supplier
- `PriceManufacturerStandardPackage` - Sort by manufacturer standard package price

Sort orders: `Ascending` or `Descending`

### Search Options for keyword_search
Pass a list (`["InStock", "RohsCompliant"]`) or a comma-separated string (`"InStock,RohsCompliant"`); names are case-insensitive. All given options must hold.
- `InStock` - In stock now
- `NormallyStocking` - Normally stocked by DigiKey
- `RohsCompliant` / `NonRohsCompliant` - RoHS status
- `HasDatasheet`, `HasProductPhoto`, `Has3DModel`, `HasCadModel` - Has the given media
- `NewProduct` - New products only
- `ChipOutpost` - Sold through Chip Outpost

`LeadFree` is not an option in DigiKey's v4 API.

### Errors
DigiKey's own error message is passed back to the client (for example "part not found", "not eligible for Digi-Reel", or a rate limit with the Retry-After time), instead of a bare HTTP status.

## Example Usage

The server exposes MCP tools that can be used by MCP clients like Claude Desktop, or programmatically via FastMCP clients.

### Search Examples
```python
# Basic keyword search
keyword_search("resistor", limit=10)

# Search with sorting by price (lowest first)
keyword_search("capacitor", limit=5, sort_field="Price", sort_order="Ascending")

# Search with filters
keyword_search("LED", limit=10, search_options=["InStock", "RohsCompliant"])

# Only one manufacturer: look up its ID first
search_manufacturers("texas")
keyword_search("ADC", manufacturer_id=296, search_options=["InStock"])

# Get product details
product_details("296-8875-1-ND")

# Get pricing for specific quantity
get_product_pricing("296-8875-1-ND", requested_quantity=100)

# DigiKey's full, untrimmed response
product_details("296-8875-1-ND", raw=True)
```

## Changes from bengineer19/digikey_mcp

This is a maintained fork of [bengineer19/digikey_mcp](https://github.com/bengineer19/digikey_mcp). Fixes:
- `USE_SANDBOX` was inverted: `USE_SANDBOX=false` sent requests to the sandbox. Leaving it unset still means production.
- The OAuth token was fetched once at startup and never renewed, so every call failed with 401 after about 10 minutes. It now renews before expiry and retries once on 401.
- `keyword_search` filters (`manufacturer_id`, `category_id`, `search_options`) were sent under field names DigiKey ignores, so results were unfiltered. They now go in `FilterOptionsRequest`.
- `get_product_pricing` called an endpoint that doesn't exist (404). It now uses `pricingbyquantity`.
- Part numbers containing `/` or `#` broke the request URL.
- Requests had no timeout.
- The client ID is no longer written to the log.

Changes in behaviour:
- Responses are trimmed by default (see [Response size](#response-size)); `raw=True` or `RAW_RESPONSES=true` restores the full responses.
- `search_manufacturers` and `search_categories` take an optional `name` to search by.
- `search_product_substitutions` no longer takes `search_options` or `exclude_marketplace`: DigiKey's substitutions endpoint ignores both (and `limit`), so they never had any effect. `limit` and the new `in_stock_only` are applied by the server instead.
- Search option names follow DigiKey v4 (`RohsCompliant`, not `RoHSCompliant`; matching is case-insensitive). `LeadFree` no longer exists in v4.

## Claude Desktop Integration

Add this to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "digikey": {
      "command": "uv",
      "args": ["run", "python", "digikey_mcp_server.py"],
      "cwd": "/path/to/project"
    }
  }
}
``` 