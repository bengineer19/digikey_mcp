"""DigiKey MCP server (Product Information API v4).

Replies are trimmed by default to the fields useful for choosing parts, to keep
them small enough for a model's context. Pass raw=True to any tool, or set
RAW_RESPONSES=true, to get DigiKey's unmodified JSON instead.
"""
import logging
import os
import time
from typing import Annotated, Literal, Optional, Union
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("digikey_mcp")

load_dotenv()  # reads .env next to this file
CLIENT_ID = os.getenv("CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("CLIENT_SECRET", "").strip()
USE_SANDBOX = os.getenv("USE_SANDBOX", "false").strip().lower() == "true"
RAW_DEFAULT = os.getenv("RAW_RESPONSES", "false").strip().lower() == "true"

API_BASE = "https://sandbox-api.digikey.com" if USE_SANDBOX else "https://api.digikey.com"
TOKEN_URL = f"{API_BASE}/v1/oauth2/token"
SEARCH = f"{API_BASE}/products/v4/search"
TIMEOUT = 30

mcp = FastMCP("DigiKey MCP Server")

Id = Union[int, str]
Quantity = Annotated[int, Field(ge=1)]
Limit = Annotated[int, Field(ge=1, le=50)]
OptLimit = Optional[Annotated[int, Field(ge=1)]]  # None means no limit
Raw = Annotated[bool, Field(description="Return DigiKey's unmodified JSON response instead of the trimmed summary")]
SearchOption = Literal[
    "InStock", "NormallyStocking", "RohsCompliant", "NonRohsCompliant", "HasDatasheet",
    "HasProductPhoto", "Has3DModel", "HasCadModel", "NewProduct", "ChipOutpost",
]
_OPTION_NAMES = {o.lower(): o for o in SearchOption.__args__}


def _search_options(value):
    """Accept a list or the older comma-separated string, matching names case-insensitively."""
    if value is None:
        return None
    items = value.split(",") if isinstance(value, str) else value
    out = []
    for item in (i.strip() for i in items):
        if not item:
            continue
        if item.lower() not in _OPTION_NAMES:
            raise ToolError(f"Unknown search option {item!r}. Valid options: {', '.join(SearchOption.__args__)}")
        out.append(_OPTION_NAMES[item.lower()])
    return out or None


def _limited(rows, limit):
    return rows if limit is None else rows[:limit]


SortField = Literal[
    "Packaging", "ProductStatus", "DigiKeyProductNumber", "ManufacturerProductNumber", "Manufacturer",
    "MinimumQuantity", "QuantityAvailable", "Price", "Supplier", "PriceManufacturerStandardPackage",
]

# --- HTTP ---------------------------------------------------------------

_token = None
_token_expires_at = 0.0


def _send(method, url, **kwargs):
    try:
        return requests.request(method, url, timeout=TIMEOUT, **kwargs)
    except requests.RequestException as e:
        raise ToolError(f"Could not reach DigiKey: {type(e).__name__}") from e


def _error_text(resp):
    """DigiKey's own explanation, which its status codes alone don't give."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300] or resp.reason
    if not isinstance(body, dict):
        return str(body)[:300]
    parts = [body.get("detail") or body.get("ErrorMessage") or body.get("title") or resp.reason]
    if isinstance(body.get("errors"), dict):
        parts += [f"{k}: {v}" for k, v in body["errors"].items()]
    return "; ".join(str(p) for p in parts)


def _get_token(force=False):
    """Return a cached token, renewing it shortly before it expires."""
    global _token, _token_expires_at
    if force or _token is None or time.monotonic() >= _token_expires_at:
        if not CLIENT_ID or not CLIENT_SECRET:
            raise ToolError("CLIENT_ID and CLIENT_SECRET must be set in the server's .env file")
        resp = _send("POST", TOKEN_URL, data={
            "grant_type": "client_credentials", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        })
        if resp.status_code != 200:
            raise ToolError(f"DigiKey login failed ({resp.status_code}): {_error_text(resp)}")
        body = resp.json()
        _token = body["access_token"]
        _token_expires_at = time.monotonic() + max(int(body.get("expires_in", 300)) - 60, 0)
    return _token


def _call(method, path, customer_id="0", **kwargs):
    url = f"{SEARCH}/{path}"
    for attempt in (1, 2):
        resp = _send(method, url, headers={
            "Authorization": f"Bearer {_get_token(force=attempt == 2)}",
            "X-DIGIKEY-Client-Id": CLIENT_ID,
            "X-DIGIKEY-Locale-Site": "US",
            "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": "USD",
            "X-DIGIKEY-Customer-Id": str(customer_id),
        }, **kwargs)
        if resp.status_code != 401:
            break
    logger.info("%s %s -> %s", method, path, resp.status_code)
    if resp.status_code == 429:
        raise ToolError(f"DigiKey rate limit reached. Retry after: {resp.headers.get('Retry-After', 'unknown')} seconds")
    if resp.status_code != 200:
        raise ToolError(f"DigiKey error {resp.status_code}: {_error_text(resp)}")
    return resp.json()


def _part(product_number):
    return quote(product_number.strip(), safe="")  # part numbers can contain / and #


# --- Reply trimming -----------------------------------------------------

def _url(u):
    if not u:
        return None
    if u.startswith("//"):
        return "https:" + u
    return "https://www.digikey.com" + u if u.startswith("/") else u


def _category_path(cat):
    names = []
    while cat:
        names.append(cat.get("Name"))
        last = cat.get("CategoryId")
        cat = (cat.get("ChildCategories") or [None])[0]
    return {"id": last, "path": " > ".join(n for n in names if n)} if names else None


def _summary(p):
    """Short form of a product, for lists."""
    out = {
        "part_number": p.get("ManufacturerProductNumber"),
        "manufacturer": (p.get("Manufacturer") or {}).get("Name"),
        "description": (p.get("Description") or {}).get("ProductDescription"),
        "unit_price": p.get("UnitPrice"),
        "stock": p.get("QuantityAvailable"),  # None means DigiKey gave no figure
        "status": (p.get("ProductStatus") or {}).get("Status"),
        "packaging": [{
            "digikey_number": v.get("DigiKeyProductNumber"),
            "type": (v.get("PackageType") or {}).get("Name"),
            "min_order": v.get("MinimumOrderQuantity"),
            "stock": v.get("QuantityAvailableforPackageType"),
            "marketplace": v.get("MarketPlace"),
        } for v in p.get("ProductVariations") or []],
        "datasheet": _url(p.get("DatasheetUrl")),
        "url": _url(p.get("ProductUrl")),
    }
    warnings = [k for k in ("Discontinued", "EndOfLife", "Ncnr", "BackOrderNotAllowed") if p.get(k)]
    if warnings:
        out["warnings"] = warnings
    return out


def _details(p):
    out = _summary(p)
    out["detailed_description"] = (p.get("Description") or {}).get("DetailedDescription")
    for row, v in zip(out["packaging"], p.get("ProductVariations") or []):
        row["standard_package"] = v.get("StandardPackage")
        row["tariff_active"] = v.get("TariffActive")
        row["digi_reel_fee"] = v.get("DigiReelFee")
        for key, name in (("StandardPricing", "price_breaks"), ("MyPricing", "my_price_breaks")):
            if v.get(key):
                row[name] = [{"qty": b.get("BreakQuantity"), "unit_price": b.get("UnitPrice")} for b in v[key]]
    out["parameters"] = {x.get("ParameterText"): x.get("ValueText") for x in p.get("Parameters") or []}
    out["category"] = _category_path(p.get("Category"))
    out["normally_stocking"] = p.get("NormallyStocking")
    out["lead_weeks"] = p.get("ManufacturerLeadWeeks")
    out["base_part"] = (p.get("BaseProductNumber") or {}).get("Name")
    out["series"] = (p.get("Series") or {}).get("Name")
    out["compliance"] = p.get("Classifications")
    out["other_numbers"] = p.get("OtherNames")
    out["photo"] = _url(p.get("PhotoUrl"))
    return out


def _flatten(categories, prefix=""):
    for c in categories or []:
        path = prefix + (c.get("Name") or "")
        yield {"id": c.get("CategoryId"), "path": path, "products": c.get("ProductCount")}
        yield from _flatten(c.get("Children"), path + " > ")


# --- Tools --------------------------------------------------------------

@mcp.tool()
def keyword_search(
    keywords: str,
    limit: Limit = 5,
    offset: Annotated[int, Field(ge=0)] = 0,
    manufacturer_id: Optional[Id] = None,
    category_id: Optional[Id] = None,
    search_options: Optional[Union[list[SearchOption], str]] = None,
    sort_field: Optional[SortField] = None,
    sort_order: Literal["Ascending", "Descending"] = "Ascending",
    raw: Raw = RAW_DEFAULT,
):
    """Search DigiKey products by keyword or part number. Returns short summaries;
    use product_details for parameters and price breaks.

    Args:
        keywords: Search terms or part numbers
        limit: Maximum number of results, 1-50
        offset: Number of results to skip, for paging
        manufacturer_id: Only this manufacturer (ID from search_manufacturers)
        category_id: Only this category (ID from search_categories)
        search_options: Filters that must all hold, e.g. ["InStock", "RohsCompliant"]
            (a comma-separated string also works)
        sort_field: Field to sort by; omit for relevance
        sort_order: Ascending or Descending
        raw: Return DigiKey's full response instead of summaries
    """
    body = {"Keywords": keywords, "Limit": limit, "Offset": offset}
    filters = {}
    if manufacturer_id is not None:
        filters["ManufacturerFilter"] = [{"Id": str(manufacturer_id)}]
    if category_id is not None:
        filters["CategoryFilter"] = [{"Id": str(category_id)}]
    search_options = _search_options(search_options)
    if search_options:
        filters["SearchOptions"] = search_options
    if filters:
        body["FilterOptionsRequest"] = filters
    if sort_field:
        body["SortOptions"] = {"Field": sort_field, "SortOrder": sort_order}
    d = _call("POST", "keyword", json=body)
    if raw:
        return d
    out = {"total": d.get("ProductsCount") or 0, "products": [_summary(p) for p in d.get("Products") or []]}
    if d.get("ExactMatches"):
        out["exact_matches"] = [_summary(p) for p in d["ExactMatches"]]
    return out


@mcp.tool()
def product_details(product_number: str, manufacturer_id: Optional[Id] = None, customer_id: Id = "0",
                    raw: Raw = RAW_DEFAULT):
    """Get full details for one product: stock, status, price breaks, parameters, compliance.

    Args:
        product_number: DigiKey or manufacturer part number
        manufacturer_id: Manufacturer ID, if the part number is ambiguous
        customer_id: Customer ID for account pricing (default "0")
        raw: Return DigiKey's full response instead of the trimmed details
    """
    params = {} if manufacturer_id is None else {"manufacturerId": manufacturer_id}
    d = _call("GET", f"{_part(product_number)}/productdetails", customer_id, params=params)
    return d if raw else _details(d["Product"])


@mcp.tool()
def search_manufacturers(name: Optional[str] = None, limit: OptLimit = 50, raw: Raw = RAW_DEFAULT):
    """Find manufacturer IDs by name. Without a name, lists all manufacturers.

    Args:
        name: Part of the manufacturer's name, e.g. "texas"
        limit: Maximum number of manufacturers to return (default 50); null for all
        raw: Return DigiKey's full, unfiltered list (name and limit are ignored)
    """
    d = _call("GET", "manufacturers")
    if raw:
        return d
    needle = (name or "").strip().lower()
    found = [m for m in d.get("Manufacturers") or [] if needle in (m.get("Name") or "").lower()]
    return {"total": len(found), "manufacturers": _limited(found, limit)}


@mcp.tool()
def search_categories(name: Optional[str] = None, limit: OptLimit = 50, raw: Raw = RAW_DEFAULT):
    """Find category IDs by name. Without a name, lists only the top-level categories.

    Args:
        name: Text to find in the category path, e.g. "ceramic capacitors"
        limit: Maximum number of matches to return (default 50); null for all
        raw: Return DigiKey's full category tree (name and limit are ignored)
    """
    d = _call("GET", "categories")
    if raw:
        return d
    top = d.get("Categories") or []
    if not name:
        rows = [{"id": c.get("CategoryId"), "path": c.get("Name"), "products": c.get("ProductCount")} for c in top]
        return {"total": len(rows), "categories": rows}
    words = name.lower().split()
    rows = [r for r in _flatten(top) if all(w in r["path"].lower() for w in words)]
    return {"total": len(rows), "categories": _limited(rows, limit)}


@mcp.tool()
def get_category_by_id(category_id: int, raw: Raw = RAW_DEFAULT):
    """Get a category and its subcategories.

    Args:
        category_id: The category ID
        raw: Return DigiKey's full response instead of the flattened list
    """
    d = _call("GET", f"categories/{category_id}")
    return d if raw else {"categories": list(_flatten([d["Category"]]))}


@mcp.tool()
def search_product_substitutions(product_number: str, limit: OptLimit = 10, in_stock_only: bool = False,
                                 raw: Raw = RAW_DEFAULT):
    """Get DigiKey's listed substitutes for a product. Check each against its datasheet:
    "Similar" substitutes may differ in pinout or ratings.

    Args:
        product_number: The product to replace
        limit: Maximum number of substitutes (default 10); null for all
        in_stock_only: Leave out substitutes with no stock
        raw: Return DigiKey's full response (limit and in_stock_only are ignored)
    """
    d = _call("GET", f"{_part(product_number)}/substitutions")
    if raw:
        return d
    rows = [{
        "type": s.get("SubstituteType"),
        "part_number": s.get("ManufacturerProductNumber"),
        "manufacturer": (s.get("Manufacturer") or {}).get("Name"),
        "description": s.get("Description"),
        "unit_price": s.get("UnitPrice"),
        "stock": s.get("QuantityAvailable"),
        "digikey_number": s.get("DigiKeyProductNumber"),
        "url": _url(s.get("ProductUrl")),
    } for s in d.get("ProductSubstitutes") or []]
    if in_stock_only:
        rows = [r for r in rows if r["stock"]]
    return {"total": len(rows), "substitutes": _limited(rows, limit)}


@mcp.tool()
def get_product_media(product_number: str, raw: Raw = RAW_DEFAULT):
    """Get datasheet, image, CAD model and video links for a product.

    Args:
        product_number: DigiKey or manufacturer part number
        raw: Return DigiKey's full response instead of the trimmed list
    """
    d = _call("GET", f"{_part(product_number)}/media")
    if raw:
        return d
    return {"media": [{"type": m.get("MediaType"), "title": m.get("Title"), "url": _url(m.get("Url"))}
                      for m in d.get("MediaLinks") or []]}


@mcp.tool()
def get_product_pricing(product_number: str, requested_quantity: Quantity = 1,
                        manufacturer_id: Optional[Id] = None, customer_id: Id = "0", raw: Raw = RAW_DEFAULT):
    """Get the ways to buy a given quantity of a product, with total prices.

    Args:
        product_number: DigiKey or manufacturer part number
        requested_quantity: Quantity wanted
        manufacturer_id: Manufacturer ID, if the part number is ambiguous
        customer_id: Customer ID for account pricing (default "0")
        raw: Return DigiKey's full response instead of the trimmed options
    """
    params = {} if manufacturer_id is None else {"manufacturerId": manufacturer_id}
    d = _call("GET", f"{_part(product_number)}/pricingbyquantity/{requested_quantity}", customer_id, params=params)
    if raw:
        return d

    def options(key):
        return [{
            "option": o.get("PricingOption"),
            "quantity": o.get("TotalQuantityPriced"),
            "total_price": o.get("TotalPrice"),
            "items": [{
                "digikey_number": p.get("DigiKeyProductNumber"),
                "packaging": (p.get("PackageType") or {}).get("Name"),
                "quantity": p.get("QuantityPriced"),
                "unit_price": p.get("UnitPrice"),
                "min_order": p.get("MinimumOrderQuantity"),
                "tariff_active": (p.get("TariffInformation") or {}).get("TariffActive"),
            } for p in o.get("Products") or []],
        } for o in d.get(key) or []]

    out = {"part_number": d.get("ManufacturerPartNumber"), "requested_quantity": requested_quantity,
           "options": options("StandardPricingOptions")}
    if d.get("MyPricingOptions"):
        out["my_options"] = options("MyPricingOptions")
    return out


@mcp.tool()
def get_digi_reel_pricing(product_number: str, requested_quantity: Quantity, customer_id: Id = "0",
                          raw: Raw = RAW_DEFAULT):
    """Get Digi-Reel (custom-length reel) pricing.

    Args:
        product_number: DigiKey number of the Digi-Reel packaging, e.g. 296-47817-6-ND
        requested_quantity: Quantity wanted
        customer_id: Customer ID for account pricing (default "0")
        raw: Return DigiKey's full response, including locale info
    """
    d = _call("GET", f"{_part(product_number)}/digireelpricing", customer_id,
              params={"requestedQuantity": requested_quantity})
    if not raw:
        d.pop("SearchLocaleUsed", None)
    return d


def main():
    mcp.run()


if __name__ == "__main__":
    main()
