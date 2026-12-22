"""Tests for HMT Watches HTML parsing and false-positive guards."""

from tracker.scraper import (
    extract_product_id_from_url,
    parse_catalog_html,
    parse_product_html,
    validate_hmt_url,
)

# Mirrors real hmtwatches.in product page structure including the dummy Quick View modal
SOLD_OUT_WITH_QUICKVIEW_TRAP = """
<html>
<head>
  <title>HMT Kohinoor Quartz B1 Maroon - Official Web Site of HMT Watches</title>
  <meta property="og:image" content="/storage/app/public/image/all_images/0701261427747060.jpg" />
</head>
<body>
  <header><a href="/cart">Add To Cart</a></header>
  <main class="product-detail">
    <h1>HMT Kohinoor Quartz B1 Maroon</h1>
    <div class="price">MRP 2899</div>
    <div class="stock-status">Out Of Stock</div>
    <div class="actions">
      <button type="button" onclick="notify_me(1098)">Notify Me</button>
    </div>
    <table>
      <tr><th>Model No.</th><td>Kohinoor Quartz</td></tr>
      <tr><th>Collection</th><td>Kohinoor</td></tr>
      <tr><th>Movement</th><td>Quartz</td></tr>
      <tr><th>Dial Color</th><td>Maroon</td></tr>
      <tr><th>Case width (3H-9H)</th><td>35.6 mm</td></tr>
    </table>
  </main>
  <section class="related-products">
    <div class="card">HMT Kohinoor Quartz B1 Yellow - RS. 2899 <button>Add To Cart</button></div>
  </section>
  <footer>
    <div class="modal" id="quickViewModal">
      <h5>Product Quick View</h5>
      <p>HMT Grandeur Jet Black Gold 22MM</p>
      <p>Rs 75.00</p>
      <button onclick="add_cart(999)">Add To Cart</button>
    </div>
  </footer>
</body>
</html>
"""

IN_STOCK_HTML = """
<html>
<body>
  <main class="product-detail">
    <h1>HMT Men's Tareeq Automatic SS White</h1>
    <div>MRP 11,599</div>
    <div class="actions">
      <button type="button" onclick="add_cart(1223)">Add To Cart</button>
    </div>
    <table>
      <tr><th>Movement</th><td>Automatic</td></tr>
      <tr><th>Dial Color</th><td>White</td></tr>
    </table>
  </main>
</body>
</html>
"""

COMING_SOON_HTML = """
<html>
<body>
  <main class="product-detail">
    <h1>HMT Kohinoor Automatic Maroon</h1>
    <div>MRP 11199</div>
    <span class="badge">Coming Soon</span>
  </main>
</body>
</html>
"""

CONFLICTING_HTML = """
<html>
<body>
  <main class="product-detail">
    <h1>HMT Test Conflict</h1>
    <div>Out Of Stock</div>
    <button onclick="add_cart(55)">Add To Cart</button>
  </main>
</body>
</html>
"""


def test_quickview_modal_does_not_trigger_false_positive():
    url = "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon"
    parsed = parse_product_html(SOLD_OUT_WITH_QUICKVIEW_TRAP, url)
    assert parsed.product_id == "1098"
    assert parsed.name == "HMT Kohinoor Quartz B1 Maroon"
    assert parsed.status == "out_of_stock"
    assert parsed.price == 2899.0
    assert parsed.model_no == "Kohinoor Quartz"
    assert parsed.collection == "Kohinoor"
    assert parsed.movement == "Quartz"
    assert parsed.dial_color == "Maroon"
    assert parsed.case_width == "35.6 mm"
    assert parsed.image_url == "https://www.hmtwatches.in/storage/app/public/image/all_images/0701261427747060.jpg"


def test_in_stock_detection_and_js_product_id():
    url = "https://www.hmtwatches.in/product_overview?id=eyJencryptedToken"
    parsed = parse_product_html(IN_STOCK_HTML, url)
    assert parsed.status == "in_stock"
    assert parsed.product_id == "1223"
    assert parsed.price == 11599.0
    assert parsed.movement == "Automatic"
    assert parsed.dial_color == "White"


def test_coming_soon_detection():
    parsed = parse_product_html(COMING_SOON_HTML, "https://www.hmtwatches.in/product-986-hmt-kohinoor-automatic-maroon")
    assert parsed.status == "coming_soon"
    assert parsed.price == 11199.0


def test_conflicting_signals_returns_unknown():
    parsed = parse_product_html(CONFLICTING_HTML, "https://www.hmtwatches.in/product-55-conflict")
    assert parsed.status == "unknown"


def test_url_validation_and_id_extraction():
    assert extract_product_id_from_url("https://www.hmtwatches.in/product-687-hmt-tareeq-quartz-sunray-blue") == "687"
    assert validate_hmt_url("hmtwatches.in/product-686-tareeq") == "https://hmtwatches.in/product-686-tareeq"
    try:
        validate_hmt_url("https://example.com/product-1")
        assert False, "Expected ValueError for non-HMT domain"
    except ValueError:
        pass


def test_catalog_html_parsing():
    html = """
    <html><body>
      <div class="product-card">
        <a href="/product-686-hmt-tareeq-quartz-turquoise-blue" title="HMT Tareeq Quartz Turquoise Blue">
          <img src="/storage/app/public/image/t1.jpg" alt="Tareeq" />
        </a>
        <div>RS. 2499</div><span>Out Of Stock</span>
      </div>
      <div class="product-card">
        <a href="/product-687-hmt-tareeq-quartz-sunray-blue" title="HMT Tareeq Quartz Sunray Blue"></a>
        <div>RS. 2499</div><button>Add To Cart</button>
      </div>
    </body></html>
    """
    items = parse_catalog_html(html, "https://www.hmtwatches.in/hmt_premium_watches")
    assert len(items) == 2
    assert items[0].product_id == "686"
    assert items[0].status == "out_of_stock"
    assert items[1].product_id == "687"
    assert items[1].status == "in_stock"


def test_inline_js_stock_quantity_extraction():
    html = """
    <html><body>
      <main class="product-detail">
        <h1>HMT Sangam MGSS 06 White</h1>
        <div>MRP 3299</div>
        <a class="add-to-cart btn btn-default update_cart_product">add to cart</a>
      </main>
      <script>
        var prodQty = parseInt("94");
        var prodMaxOrdQtry = parseInt("1");
        var prodInStock = "yes";
      </script>
    </body></html>
    """
    parsed = parse_product_html(html, "https://www.hmtwatches.in/product-1205-hmt-sangam-mgss-06-white")
    assert parsed.status == "in_stock"
    assert parsed.available_qty == 94
    assert parsed.max_order_qty == 1


def test_inline_js_prod_in_stock_no_blocks_stale_buy_button():
    html = """
    <html><body>
      <main class="product-detail">
        <h1>HMT Kohinoor Quartz B1 Maroon</h1>
        <div>MRP 2899</div>
        <a class="add-to-cart btn btn-default update_cart_product">add to cart</a>
      </main>
      <script>
        var prodQty = parseInt("0");
        var prodMaxOrdQtry = parseInt("1");
        var prodInStock = "no";
      </script>
    </body></html>
    """
    parsed = parse_product_html(html, "https://www.hmtwatches.in/product-1098-hmt-kohinoor-quartz-b1-maroon")
    assert parsed.status == "unknown"
    assert parsed.available_qty == 0
    assert parsed.max_order_qty == 1

