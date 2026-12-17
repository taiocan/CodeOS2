"""HTML views for the reservation service; no state is kept in the browser layer."""
from __future__ import annotations

import json
from base64 import b64decode, b64encode
from datetime import date
from html import escape
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode

BOOKINGS = "/bookings"
OPERATOR = "/operator"
CATALOG = "/resources"
CUSTOMERS = "/customers"
EXPORT = "/operator/export.json"
EXPORT_GUIDE = "/operator/export-guide"
STYLES = Path(__file__).with_name("booking.css").read_text(encoding="utf-8")
BOOKING_ACTIONS = ("release", "extend", "transfer")
STOCK_ACTIONS = ("restock", "withdraw")
RESOURCE_LIST_TITLE = "All active bookings for this resource (all dates and undated)"


def booking_id(path: str) -> str | None:
    prefix = BOOKINGS + "/"
    if path.startswith(prefix):
        segment = path[len(prefix):]
        if segment and "/" not in segment:
            return unquote(segment)
    return None


def booking_url(identifier: str) -> str:
    return BOOKINGS + "/" + quote(identifier, safe="")


def _record_id(path: str, collection: str) -> str | None:
    prefix = collection + "/"
    if path.startswith(prefix):
        segment = path[len(prefix):]
        if len(segment) == 32 and all(c in "0123456789abcdef" for c in segment):
            return segment
    return None


def resource_id(path: str) -> str | None:
    return _record_id(path, CATALOG)


def customer_id(path: str) -> str | None:
    return _record_id(path, CUSTOMERS)


def customer_url(identifier: str) -> str:
    return CUSTOMERS + "/" + quote(identifier, safe="")


def resource_url(identifier: str) -> str:
    return CATALOG + "/" + quote(identifier, safe="")


def _day_url(url: str, day: str | None, customer: str | None = None) -> str:
    params = {}
    if day:
        params["date"] = day
    if customer:
        params["customer"] = customer
    return url + "?" + urlencode(params) if params else url


def _date_fact(day: str | None) -> str:
    if day is None:
        return '<span data-booking="date" data-booking-value="undated">Undated</span>'
    return f'<time data-booking="date" datetime="{day}">{day}</time>'


def _source_value(key: str) -> str:
    # Form submission can normalize line breaks and HTML cannot carry NUL
    # literally. Use ASCII to carry the exact source from the rendered snapshot.
    return b64encode(key.encode("utf-8")).decode("ascii")


def decode_source(value: str) -> str:
    return b64decode(value, validate=True).decode("utf-8")


def _page(title: str, content: str, *, area: str = "home", action: str = "") -> str:
    tabs = []
    for role, url, label in (
        ("home", "/", "Bookings"), ("catalog", CATALOG, "Resources"),
        ("customers", CUSTOMERS, "Customers"), ("operator", OPERATOR, "Operator"),
    ):
        current = ' aria-current="location"' if role == area else ""
        hook = "" if role == area == "catalog" else f' data-booking="{role}"'
        tabs.append(f'<a href="{url}"{hook}{current}>{label}</a>')
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · Inventory bookings</title>
  <style>{STYLES}</style>
</head>
<body>
  <header><nav aria-label="Main">
    <div class="brand">
      <svg width="30" height="32" viewBox="0 0 30 32" fill="none" stroke="currentColor"
           stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
        <path d="M2 9 15 2l13 7-13 7zM2 16l13 7 13-7M2 23l13 7 13-7"/>
      </svg>Inventory bookings
    </div>
    <div class="tabs">{"".join(tabs)}</div>
  </nav></header>
  <main>
    <div class="heading"><h1>{escape(title)}</h1>{action}</div>
    {content}
  </main>
</body>
</html>
'''


def _attribute(value: str) -> str:
    # Entity-encode CR so HTML newline normalization doesn't change the value.
    return escape(value).replace("\r", "&#13;")


def _text_fact(hook: str, value: str) -> str:
    # Show edge whitespace and controls unambiguously. HTML attributes cannot
    # round-trip NUL, so for strings containing it only show the JSON notation.
    printable = value.isprintable()
    shown = value if printable and value == value.strip() else json.dumps(value, ensure_ascii=not printable)
    semantic = f' data-booking-value="{_attribute(value)}"' if "\0" not in value else ""
    return f'<bdi data-booking="{hook}"{semantic}>{escape(shown)}</bdi>'


def _key(value: str) -> str:
    return _text_fact("key", value)


_ERROR_MESSAGES = {
    "form": "Submit one booking key, one quantity and at most one customer.",
    "customer": "Customer not found. Choose a customer from the list and retry with the same key.",
    "mismatch": "This booking has a different customer selection. Nothing changed. Retry with the original customer or use a new key.",
    "date": "Enter a valid Gregorian date (YYYY-MM-DD), or leave the date blank for undated bookings.",
    "key": "Enter a booking key.",
    "quantity": "Enter a whole number greater than zero for the quantity.",
    "cancelled": "That key belongs to a cancelled booking. Use a new key to make a new booking.",
    "conflict": (
        "That key is already bound. To retry, use the original quantity and, if choosing a resource, "
        "the original resource and date. For a new booking, use a new key."
    ),
    "stock": "There are not enough units available. Try a smaller quantity or retry when more units are available.",
    "creation": "The booking could not be created. Check your key and quantity and try again.",
}


def creation_refusal(reason: str) -> str:
    code = {"unknown customer": "customer", "customer mismatch": "mismatch",
            "cancelled": "cancelled", "conflicting payload": "conflict", "insufficient stock": "stock"}
    return code.get(reason, "creation")


def _availability(available: int, label: str = "Default inventory") -> str:
    return f'''<div class="stock"><span>{label}</span>
      <span><strong data-booking="available">{available}</strong> available</span></div>'''


def _catalog_link(day: str | None = None, customer: str | None = None) -> str:
    return f'<a href="{escape(_day_url(CATALOG, day, customer))}" data-booking="catalog">Resource catalog</a>'


def _customer_link(booking) -> str:
    if booking["customer_id"] is None:
        return "Unassigned"
    url = customer_url(booking["customer_id"])
    return f'<a href="{url}" data-booking="customer-open">{_text_fact("customer-name", booking["customer_name"])}</a>'


def _resource_name(booking) -> str:
    name = booking.get("resource_name")
    return "Default inventory" if name is None else name


def _listing(bookings, *, title: str = "Active bookings", show_customer: bool = True) -> str:
    rows = []
    for booking in bookings:
        url = escape(booking_url(booking["id"]))
        resource = _text_fact("resource-name", _resource_name(booking))
        date_label = _date_fact(booking["booking_day"])
        customer = f' · {_customer_link(booking)}' if show_customer and booking["customer_id"] else ""
        rows.append(f'''<li class="line" data-booking="row">
          <div><a href="{url}" data-booking="open">{_key(booking['key'])}</a>
            <div class="muted">{resource} · {date_label}{customer}</div>
          </div>
          <div class="units"><strong data-booking="quantity">{booking['quantity']}</strong><small>held</small></div>
        </li>''')
    listing = "<ul>" + "".join(rows) + "</ul>" if rows else '''
      <div class="empty">
        <svg width="44" height="44" viewBox="0 0 44 44" fill="none" stroke="currentColor" stroke-width="2"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="5" y="8" width="34" height="31" rx="5"/><path d="M5 17h34M14 4v8M30 4v8M16 28l4 4 8-9"/>
        </svg>
        <strong>No active bookings</strong>New bookings will appear here.
      </div>'''
    return f'''<section data-booking="list">
      <div class="line"><h2>{title}</h2><span class="count">{len(rows)}</span></div>
      {listing}
    </section>'''


def _error(message: str | None) -> str:
    return f'<p class="error" data-booking="error" role="alert">{escape(message)}</p>' if message else ""


def _create_form(
    url: str, customers, query: str, *, named: bool = False, day: str | None = None, draft=None
) -> str:
    params = parse_qs(query)
    error = params.get("error", [""])[0]
    key, quantity, selection = draft or ("", "", params.get("customer", [""])[0])
    options = ['<option value="">No customer</option>']
    for customer in customers:
        identifier = customer["customer_id"]
        selected = " selected" if selection == identifier else ""
        contact = " · " + customer["contact"] if customer["contact"] else ""
        label = escape(customer["name"] + contact + " · " + identifier[:8])
        options.append(f'<option value="{identifier}"{selected}>{label}</option>')
    date_field = f'''<label for="create-date">Booking date <small>· blank for undated</small></label>
        <input id="create-date" name="date" type="date" data-booking="date" value="{day or ''}">''' if named else ""
    target = ", resource and date" if named else ""
    return f'''
      {_error(_ERROR_MESSAGES.get(error))}
      <form method="post" action="{escape(_day_url(url, day))}" data-booking="create">
        <label for="create-key">Booking key</label>
        <input id="create-key" name="key" data-booking="key" type="text" value="{_attribute(key)}"
               required spellcheck="false" autocapitalize="none" aria-describedby="retry-help">
        <p id="retry-help" class="hint">Use a unique key. To retry, reuse the key and original quantity{target}.</p>
        <label for="create-quantity">Quantity</label>
        <input id="create-quantity" name="quantity" data-booking="quantity" type="text" value="{escape(quantity)}"
               required inputmode="numeric" pattern="[0-9]+">
        {date_field}
        <label for="create-customer">Customer <small>· optional</small></label>
        <select id="create-customer" name="customer_id" data-booking="customer">{"".join(options)}</select>
        <p class="hint"><a href="{CUSTOMERS}#add">Add a new customer</a></p>
        <button type="submit">Create booking</button>
      </form>'''


def overview(available, bookings, customers, *, query: str, draft=None) -> str:
    return _page("Bookings", f'''
    <div class="split">
      <section>
        <h2>New booking</h2>
        {_availability(available)}
        {_create_form(BOOKINGS, customers, query, draft=draft)}
      </section>
      {_listing(bookings, title="All active bookings")}
    </div>''', action=f'<a class="button secondary" href="{CATALOG}">Book a named resource →</a>')


def _date_picker(url: str, day: str | None, customer: str | None = None) -> str:
    carry = f'<input type="hidden" name="customer" value="{_attribute(customer)}">' if customer else ""
    undated = escape(_day_url(url, None, customer))
    return f'''<div class="tools">
      <form class="picker" method="get" action="{url}" data-booking="date-view">
        {carry}
        <label for="view-date">View date</label>
        <input id="view-date" name="date" type="date" data-booking="date" value="{day or ''}">
        <button type="submit">Apply date</button>
      </form>
      <a href="{undated}" data-booking="date-view" data-booking-value="undated">View undated</a>
    </div>'''


def invalid_date(url: str) -> str:
    return _page("Invalid date", f'''
    {_error(_ERROR_MESSAGES["date"])}
    {_date_picker(url, None)}
    <p>{_catalog_link()}</p>''', area="catalog")


def catalog(resources, customer, *, day: str | None, query: str) -> str:
    selection = customer["customer_id"] if customer else None
    context = ""
    if customer:
        context = f'''<div class="stock">
          <span>Booking for {_text_fact("customer-name", customer["name"])} · #{selection[:8]}</span>
          <a href="{_day_url(CATALOG, day)}">Clear customer</a></div>'''
    rows = []
    for resource in resources:
        url = escape(_day_url(resource_url(resource["resource_id"]), day, selection))
        name = _text_fact("resource-name", resource["name"])
        capacity, available = resource["capacity"], resource["available"]
        used = capacity - available
        # The exact counts remain authoritative even for very large capacities.
        width = 100 * used / capacity if capacity else 0
        state = "No capacity" if not capacity else "Idle" if not used else "Full" if not available else ""
        rows.append(f'''<li class="report" data-booking="resource-row">
          <a href="{url}" data-booking="resource-open">{name}</a>
          <div><small>Capacity</small><span data-booking="capacity">{capacity}</span></div>
          <div><small>Available</small><strong data-booking="available">{available}</strong></div>
          <div class="usage"><small>Utilization</small>
            <span data-booking="used">{used}</span> of {capacity} used
            <span class="muted">{" · " + state if state else ""}</span>
            <span class="bar" aria-hidden="true"><span style="width:{width:.3f}%"></span></span>
          </div>
        </li>''')
    listing = '''<div class="report report-head" aria-hidden="true"><span>Resource</span>
        <span>Capacity</span><span>Available</span><span>Utilization</span></div>
        <ul>''' + "".join(rows) + "</ul>" if rows else '''
        <div class="empty"><strong>No named resources yet</strong>Add a resource below to start tracking usage.</div>'''
    message = {
        "error=form": "Submit one name and one capacity using the form.",
        "error=name": "Enter a name that is not blank.",
        "error=capacity": "Enter a whole number of units, zero or greater.",
    }.get(query)
    return _page("Resource catalog", f'''
    {context}
    <section data-booking="catalog">
      <h2>Availability and utilization · {_date_fact(day)}</h2>
      <p class="muted">Usage counts units held in active bookings. Each day and the undated pool have separate capacity.</p>
      {_date_picker(CATALOG, day, selection)}
      {listing}
    </section>
    <section id="add">
      <h2>Add a resource</h2>
      {_error(message)}
      <form method="post" action="{CATALOG}" data-booking="add-resource">
        <div class="pair">
          <div><label for="resource-name">Resource name</label>
          <input id="resource-name" name="name" type="text" data-booking="resource-name" required></div>
          <div><label for="capacity">Capacity in units</label>
          <input id="capacity" name="capacity" type="text" data-booking="capacity"
                 inputmode="numeric" pattern="[0-9]+" required></div>
        </div>
        <button type="submit">Add resource</button>
      </form>
    </section>''', area="catalog", action='<a href="#add">+ Add resource</a>')


def resource_detail(identifier: str, name: str, available: int, bookings, customers, *,
                    day: str | None, query: str, draft=None) -> str:
    notice = '<p data-booking="notice" role="status">Resource added.</p>' if query == "result=added" else ""
    target = resource_url(identifier)
    url = target + BOOKINGS
    selection = draft[2] if draft else parse_qs(query).get("customer", [None])[0]
    if not any(c["customer_id"] == selection for c in customers):
        selection = None
    # Keep the undated summary's facts separate from its linked all-date list.
    listing = (_listing(bookings, title=RESOURCE_LIST_TITLE) if day is not None else
               f'''<section><h2>Resource bookings</h2>
                <p><a href="{url}" data-booking="list">{RESOURCE_LIST_TITLE} →</a></p></section>''')
    return _page("Resource details", f'''
    {notice}
    <div data-booking="resource-details">
      <section>
        <h2>{_text_fact("resource-name", name)}</h2>
        {_availability(available, _date_fact(day))}
        {_date_picker(target, day, selection)}
      </section>
      <div class="split block">
        <section>
          <h2>New booking</h2>
          {_create_form(url, customers, query, named=True, day=day, draft=draft)}
        </section>
        {listing}
      </div>
    </div>''', area="catalog", action=_catalog_link(day, selection))


def resource_listing(identifier: str, name: str, bookings) -> str:
    target = resource_url(identifier)
    return _page("Resource bookings", f'''
    <p><a href="{target}" data-booking="resource-open">{_text_fact("resource-name", name)}</a>
    · {_catalog_link()}</p>
    {_listing(bookings, title=RESOURCE_LIST_TITLE)}''', area="catalog")


def resource_not_found() -> str:
    return _page("Resource not found", f'''
    {_error("No resource matches this link. Choose a resource from the catalog to continue.")}
    <p>{_catalog_link()}</p>''', area="catalog")


_OPERATIONS = {
    "create": "Created",
    "release": "Partial release",
    "extend": "Top-up",
    "transfer": "Key transferred",
    "cancel": "Cancelled",
}


def detail(booking, history, *, query: str) -> str:
    identifier = booking["id"]
    cancelled = booking["cancelled"]
    status = "cancelled" if cancelled else "active"
    label = "Quantity refunded" if cancelled else "Quantity held"
    if booking["resource_id"] is None:
        resource = '<a href="/" data-booking="resource-name">Default inventory</a>'
    else:
        target = _day_url(resource_url(booking["resource_id"]), booking["booking_day"])
        name = _text_fact("resource-name", booking["resource_name"])
        resource = f'<a href="{target}" data-booking="resource-open">{name}</a>'
    cancel = "" if cancelled else f'''
      <form method="post" action="{escape(booking_url(identifier))}/cancel" data-booking="cancel">
        <p>Cancelling returns all units held when the request is processed.</p>
        <button class="danger" type="submit">Cancel this booking</button>
      </form>'''
    events = []
    for event in history:
        operation = event["operation"]
        count_label = "refunded" if operation == "cancel" else "held"
        events.append(f'''<li data-booking="event">
          <strong data-booking="operation" data-booking-value="{operation}">{_OPERATIONS[operation]}</strong>
          · Key: {_key(event['key'])} · <span data-booking="quantity">{event['quantity']}</span> {count_label}
        </li>''')
    timeline = "<ol>" + "\n".join(events) + "</ol>" if events else "<p>No recorded events for this booking.</p>"
    message = {
        "result=created": "Booking created.",
        "result=replayed": "This booking already existed. No units were added by this submission.",
        "result=cancelled": "Booking is cancelled. Its held units have been returned." if cancelled else "",
    }.get(query)
    notice = f'<p data-booking="notice">{escape(message)}</p>' if message else ""
    return _page("Booking details", f'''
    {notice}
    {_management_feedback(query, BOOKING_ACTIONS)}
    <div class="pair">
    <section data-booking="details">
      <h2>Booking facts</h2>
      <dl class="facts">
        <dt>Booking ID</dt><dd class="ref" data-booking="id">{escape(identifier)}</dd>
        <dt>Customer</dt><dd>{_customer_link(booking)}</dd>
        <dt>Resource</dt><dd>{resource}</dd>
        <dt>Date</dt><dd>{_date_fact(booking['booking_day'])}</dd>
        <dt>Current key</dt><dd>{_key(booking['key'])}</dd>
        <dt>Status</dt><dd class="status" data-booking="status" data-booking-value="{status}">{status.capitalize()}</dd>
        <dt>{label}</dt><dd data-booking="quantity">{booking['quantity']}</dd>
      </dl>
      {cancel}
    </section>
    <section data-booking="history">
      <h2>Booking history</h2>
      {timeline}
    </section>
    </div>
    {"" if cancelled else _booking_actions(booking)}''')


def not_found() -> str:
    return _page("Booking not found", '''
    <p class="error" data-booking="error">No booking matches this link. Return to Inventory bookings to find an active booking.</p>''')


_QUANTITY_ACTIONS = {
    "release": ("Release part of this booking", "Units to return", "Release units"),
    "extend": ("Top up this booking", "Units to add to this booking", "Top up booking"),
    "restock": ("Restock", "Units to add to available stock", "Restock units"),
    "withdraw": ("Withdraw stock", "Available units to remove", "Withdraw units"),
}

# Map store refusals to fixed feedback codes; don't put submitted values in URLs.
_REFUSALS = {
    "invalid form": ("form", "Submit each required field once using the form below."),
    "invalid key": ("key", "Enter a nonempty key. For a transfer, reopen the booking if the source is missing."),
    "invalid quantity": ("quantity", "Enter a whole number greater than zero."),
    "insufficient stock": ("stock", "There are not enough units available. Try a smaller amount or retry when more units are available."),
    "conflicting payload": ("conflict", "That request key was already used with a different quantity. Use the original quantity to retry, or choose a new key for a new request."),
    "release must leave a positive quantity": ("release", "A partial release must leave at least one unit in the booking. Enter a smaller amount, or cancel the booking to return all its units."),
    "destination already bound": ("destination", "That destination key is already bound to a booking. Use a new destination key for a new transfer."),
    "source is not current": ("source", "The booking's current key has changed. Review the current key below before submitting a new transfer."),
    "cancelled": ("cancelled", "This booking is cancelled and can no longer be changed."),
}
_DEFAULT_REFUSAL = ("failed", "The request could not be completed. Check the form and try again.")
_MANAGEMENT_ERRORS = dict([*_REFUSALS.values(), _DEFAULT_REFUSAL])
_MANAGEMENT_NOTICES = {
    "release": "Partial release accepted. The current booking is shown below.",
    "extend": "Top-up accepted. The current booking is shown below.",
    "transfer": "Key transfer accepted. The current booking is shown below.",
    "restock": "Restock accepted. The count below shows current availability.",
    "withdraw": "Withdrawal accepted. The count below shows current availability.",
}


def management_result(status: HTTPStatus, operation: str, reply: dict[str, str | int]) -> str:
    if status == HTTPStatus.OK:
        return "?result=" + operation
    if status == HTTPStatus.NOT_FOUND:
        return ""  # The booking URL already shows the unknown-booking outcome.
    code, _ = _REFUSALS.get(str(reply["error"]), _DEFAULT_REFUSAL)
    return "?error=" + code


def _management_feedback(query: str, operations: tuple[str, ...]) -> str:
    name, _, value = query.partition("=")
    if name == "error" and (message := _MANAGEMENT_ERRORS.get(value)):
        return f'<p class="error" data-booking="error" role="alert">{escape(message)}</p>'
    if name == "result" and value in operations:
        return f'<p data-booking="notice" role="status">{_MANAGEMENT_NOTICES[value]}</p>'
    return ""


def _quantity_form(url: str, action: str) -> str:
    title, quantity_label, button = _QUANTITY_ACTIONS[action]
    return f'''
    <section>
      <h2>{title}</h2>
      <form method="post" action="{escape(url)}/{action}" data-booking="{action}">
        <label for="{action}-key">Request key</label>
        <input id="{action}-key" name="key" data-booking="key" type="text"
               required spellcheck="false" autocapitalize="none" aria-describedby="request-help">
        <label for="{action}-quantity">{quantity_label}</label>
        <input id="{action}-quantity" name="quantity" data-booking="quantity" type="text"
               required inputmode="numeric" pattern="[0-9]+">
        <button type="submit">{button}</button>
      </form>
    </section>'''


_REQUEST_HELP = '''<p id="request-help">Choose a new request key for each new request.
  To retry without applying it twice, use the same action, request key and quantity.</p>'''


def operator(available: int, *, query: str) -> str:
    return _page("Operator", f'''
    {_management_feedback(query, STOCK_ACTIONS)}
    <div class="pair">
      <section>
        <h2>Resource utilization</h2>
        <p>Compare units booked and available across named resources for any date.</p>
        <a class="button secondary" href="{_day_url(CATALOG, date.today().isoformat())}"
           data-booking="utilization">View utilization →</a>
      </section>
      <section>
        <h2>Full export</h2>
        <p>Download all inventory, customer details, bookings, history and receipts. Keep this file private.</p>
        <div class="actions">
          <a class="button secondary" href="{EXPORT}" download data-booking="export">Download JSON ↓</a>
          <a href="{EXPORT_GUIDE}">Format guide</a>
        </div>
      </section>
    </div>
    <h2 class="block">Manage available stock</h2>
    {_availability(available)}
    <p>Restocking and withdrawing affect only the default inventory. Units held in bookings stay reserved.</p>
    {_REQUEST_HELP}
    <div class="pair block">
      {_quantity_form(OPERATOR, "restock")}
      {_quantity_form(OPERATOR, "withdraw")}
    </div>''', area="operator")


def _booking_actions(booking) -> str:
    url = booking_url(booking["id"])
    stock_help = (
        f'<p><a href="{OPERATOR}">Manage default stock</a> if you need more units for a top-up.</p>'
        if booking["resource_id"] is None else
        '<p>Top-ups use only this resource’s available units. Check the resource above for availability.</p>'
    )
    return f'''
    <h2 class="block">Manage this booking</h2>
    {_REQUEST_HELP}
    {stock_help}
    <div class="trio block">
    {_quantity_form(url, "release")}
    {_quantity_form(url, "extend")}
    <section>
      <h2>Transfer the booking key</h2>
      <p>This changes the current key shown above. The old key stays bound to this booking.</p>
      <form method="post" action="{escape(url)}/transfer" data-booking="transfer">
        <input name="source" type="hidden" value="{_source_value(booking['key'])}">
        <label for="transfer-key">New booking key</label>
        <input id="transfer-key" name="to_key" data-booking="to-key" type="text"
               required spellcheck="false" autocapitalize="none">
        <button type="submit">Transfer key</button>
      </form>
    </section></div>'''


def _customer_form(query: str, customer=None) -> str:
    target = customer_url(customer["customer_id"]) if customer else CUSTOMERS
    name = _attribute(customer["name"]) if customer else ""
    contact = _attribute(customer["contact"]) if customer else ""
    error = _error("Enter a customer name. Use one line for each field.") if query == "error=customer" else ""
    return f'''<section id="add">
      <h2>{"Edit customer" if customer else "Add a customer"}</h2>
      {error}
      <form method="post" action="{target}" data-booking="{"edit-customer" if customer else "add-customer"}">
        <label for="name">Name</label>
        <input id="name" name="name" data-booking="customer-name" type="text" value="{name}" required>
        <label for="contact">Contact <small>· optional</small></label>
        <input id="contact" name="contact" data-booking="contact" type="text" value="{contact}"
               placeholder="Email or phone number">
        <button type="submit">{"Save changes" if customer else "Add customer"}</button>
      </form>
    </section>'''


def customers(records, *, query: str) -> str:
    rows = []
    for customer in records:
        identifier = customer["customer_id"]
        rows.append(f'''<li class="line" data-booking="customer-row">
          <div>
            <a href="{customer_url(identifier)}" data-booking="customer-open">{_text_fact("customer-name", customer["name"])}</a>
            <div class="muted">{escape(customer["contact"]) or "No contact details"}</div>
          </div>
          <span class="ref muted">#{identifier[:8]}</span>
        </li>''')
    listing = "<ul>" + "".join(rows) + "</ul>" if rows else '''
      <div class="empty"><strong>No customers yet</strong>
        Add a customer to select them when you create a booking.</div>'''
    return _page("Customers", f'''
    <div class="split">
      {_customer_form(query)}
      <section>
        <div class="line"><h2>Customer directory</h2><span class="count">{len(rows)}</span></div>
        {listing}
      </section>
    </div>''', area="customers")


def customer_detail(customer, bookings, *, query: str) -> str:
    identifier = customer["customer_id"]
    message = {"result=added": "Customer added.", "result=updated": "Changes saved."}.get(query)
    notice = f'<p data-booking="notice" role="status">{message}</p>' if message else ""
    return _page("Customer details", f'''
    {notice}
    <section>
      <h2>{_text_fact("customer-name", customer["name"])}</h2>
      <p>{_text_fact("contact", customer["contact"]) if customer["contact"] else "No contact details"}</p>
      <p class="muted">Customer ID <span class="ref" data-booking="customer-id">{identifier}</span></p>
      <div class="actions">
        <a class="button secondary" href="/?customer={identifier}">Book default inventory</a>
        <a href="{CATALOG}?customer={identifier}">Book a named resource →</a>
      </div>
    </section>
    <div class="split block">
      {_customer_form(query, customer)}
      {_listing(bookings, title="Active bookings for this customer", show_customer=False)}
    </div>''', area="customers", action=f'<a href="{CUSTOMERS}">All customers</a>')


def customer_not_found() -> str:
    return _page("Customer not found", f'''
    {_error("No customer matches this link. Choose a customer from the directory.")}
    <a href="{CUSTOMERS}">Customer directory</a>''', area="customers")


def export_guide() -> str:
    return _page("Export format", f'''
    <article>
      <h2>Inventory bookings · version 1</h2>
      <p>Each download is one UTF-8 JSON object with <code>version</code> 1, taken at a single
      committed point in time. Keep it private. Read quantities as exact integers of arbitrary size.
      Decode JSON escapes, including escaped surrogate code units in request keys, without replacement.
      Compare decoded strings exactly, including whitespace, case and control characters.</p>
      <p>IDs are opaque strings. Collections are arrays. Only the order within each booking’s history
      carries meaning. No filters from the browser apply.</p>
      <h2>Inventory and customers</h2>
      <p><code>stock</code> is the remaining default inventory. Add quantities of active default
      bookings to get the current total. The default pool is always undated.</p>
      <p><code>resources</code> lists each named resource’s <code>resource_id</code>, <code>name</code>,
      <code>capacity</code> and <code>undated_remaining</code>. Each date has its own full capacity.
      Subtract the sum of active quantities for the same resource and date to get availability.
      The sum is utilization in units, including zero on idle days.</p>
      <p><code>customers</code> contains <code>customer_id</code>, <code>name</code> and
      <code>contact</code> (empty string if omitted). Customer fields have outer whitespace trimmed on save.
      Names need not be unique. Both directories include unused records.</p>
      <h2>Bookings and keys</h2>
      <p>Each entry in <code>bookings</code> has an <code>id</code> matching the reservation API.
      Its <code>resource_id</code> and <code>customer_id</code> refer to the directories above.
      Null means default inventory and no customer respectively. The <code>date</code> is a Gregorian
      YYYY-MM-DD string or null for undated. These three fields are the original booking associations.</p>
      <p><code>original_key</code> and <code>original_quantity</code> describe creation.
      <code>key</code> is the latest creation key. For <code>status</code> active,
      <code>quantity</code> is the current balance. For cancelled, it is the amount already refunded.</p>
      <p><code>history</code> contains recorded events in commit order, each with
      <code>operation</code>, resulting <code>key</code> and resulting <code>quantity</code>
      (refund on cancel). Older operations may predate history recording.</p>
      <p><code>bindings</code> maps every creation <code>key</code>, including transfer aliases,
      to a <code>booking_id</code> referencing <code>bookings.id</code>. Bindings survive cancellation.</p>
      <h2>Operation receipts</h2>
      <p><code>receipts</code> has one record per effective success, including those before cancellation.
      Each has <code>operation</code>, <code>booking_id</code> (null for stock actions),
      <code>request</code> and the original JSON <code>response</code>. Replays and failures add no records.</p>
      <ul>
        <li><b>create</b> uses the original key and quantity plus the target and customer recorded
        on the booking. The 201 response contains only its id. Any bound key can replay the
        original quantity while active, subject to the same explicit target, for 200 and that id.</li>
        <li><b>release</b> and <b>extend</b> use a request key and quantity scoped to the operation
        and booking. The response has id, creation key at the time, resulting quantity and
        released or added units.</li>
        <li><b>transfer</b> uses from_key and to_key on that booking. Its response is the id,
        destination key and balance at transfer.</li>
        <li><b>cancel</b> uses the booking id alone (null request). Its response contains id,
        final key, refunded quantity and cancelled status. This remains replayable after cancellation.</li>
        <li><b>restock</b> and <b>withdraw</b> use independent global request keys and quantities.
        Their responses contain the request key, units added or withdrawn and remaining stock at the time.</li>
      </ul>
      <p>All non-creation successes return 200. Historical receipts remain in the file even when
      cancellation prevents another request from succeeding.</p>
    </article>''', area="operator", action=f'<a href="{EXPORT}" download data-booking="export">Download JSON ↓</a>')
