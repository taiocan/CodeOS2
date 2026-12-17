"""HTML views for the reservation service; no state is kept in the browser layer."""
from __future__ import annotations

import json
from base64 import b64decode, b64encode
from html import escape
from http import HTTPStatus
from urllib.parse import parse_qs, quote, unquote

BOOKINGS = "/bookings"
OPERATOR = "/operator"
CATALOG = "/resources"
CUSTOMERS = "/customers"
UTILIZATION = OPERATOR + "/utilization"
EXPORT = OPERATOR + "/export"
EXPORT_GUIDE = EXPORT + "/guide"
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


def resource_id(path: str) -> str | None:
    return _record_id(path, CATALOG)


def customer_id(path: str) -> str | None:
    return _record_id(path, CUSTOMERS)


def _record_id(path: str, collection: str) -> str | None:
    prefix = collection + "/"
    if path.startswith(prefix):
        segment = path[len(prefix):]
        if len(segment) == 32 and all(c in "0123456789abcdef" for c in segment):
            return segment
    return None


def resource_url(identifier: str) -> str:
    return CATALOG + "/" + quote(identifier, safe="")


def customer_url(identifier: str) -> str:
    return CUSTOMERS + "/" + quote(identifier, safe="")


def _day_url(url: str, day: str | None) -> str:
    return url if day is None else f"{url}?date={day}"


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


def _page(title: str, content: str) -> str:
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · Inventory bookings</title>
  <style>
    * {{ box-sizing: border-box; }}
    :root {{ color-scheme: light; --ink: #172d35; --muted: #4a6066; --accent: #06665a;
             --border: #cbd9d7; --paper: #fff; --background: #f2f6f5; }}
    body {{ margin: 0; font: 1rem/1.55 system-ui, sans-serif; background: var(--background); color: var(--ink); }}
    main, nav {{ margin: auto; max-width: 68rem; padding-inline: clamp(1rem, 4vw, 2.5rem); }}
    main {{ padding-block: 1.75rem 3rem; }}
    header {{ background: #142f35; border-bottom: 4px solid #53b5a2; }}
    header a {{ display: inline-block; padding-block: .9rem; color: white; font-weight: 700; text-decoration: none; }}
    h1, h2 {{ line-height: 1.2; overflow-wrap: anywhere; }}
    h1 {{ font-size: clamp(1.85rem, 4vw, 2.55rem); letter-spacing: -.035em; margin: 0 0 1.2rem; }}
    h2 {{ font-size: 1.2rem; margin-block: 0 .65rem; }}
    p {{ margin-block: .55rem .85rem; }}
    a {{ color: var(--accent); text-underline-offset: .18em; }}
    a:hover {{ text-decoration-thickness: .14em; }}
    .card {{ margin-block: 1rem; padding: clamp(1rem, 3vw, 1.5rem); background: var(--paper);
             border: 1px solid var(--border); border-radius: .7rem; }}
    .card > :last-child {{ margin-bottom: 0; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr)); gap: 1rem; }}
    .grid > .card {{ margin-block: 0; min-width: 0; }}
    .links {{ display: flex; flex-wrap: wrap; gap: .55rem 1.25rem; align-items: center; }}
    .links a {{ font-weight: 650; }}
    .muted, .help {{ color: var(--muted); }}
    .help {{ font-size: .925rem; }}
    .availability {{ margin-top: 0; font-variant-numeric: tabular-nums; }}
    .availability strong {{ font-size: 1.7rem; line-height: 1.2; color: var(--ink); }}
    label {{ display: block; font-weight: 650; margin-top: .75rem; margin-bottom: .2rem; }}
    input, select, button {{ font: inherit; padding: .55rem .7rem; border-radius: .4rem; }}
    input:not([type=hidden]), select {{ display: block; width: 100%; max-width: 28rem; min-width: 0; color: var(--ink);
                                      border: 1px solid #728787; background: white; }}
    button {{ border: 1px solid transparent; background: var(--accent); color: white; font-weight: 650; cursor: pointer; }}
    button:hover {{ background: #054b44; }}
    form button {{ margin-top: .85rem; }}
    .danger {{ background: white; border-color: #9c3d34; color: #8b1e15; }}
    .danger:hover {{ background: #fbeeea; }}
    :focus-visible {{ outline: 3px solid #946100; outline-offset: 3px; }}
    header :focus-visible {{ outline-color: #ffce77; }}
    .error, .notice {{ border-radius: .4rem; padding: .65rem .85rem; }}
    .error {{ background: #fceeea; color: #85271f; border-left: 4px solid #a0372e; }}
    .notice {{ background: #e4f3ed; color: #155347; border-left: 4px solid #20806d; }}
    .facts {{ margin: 0; }}
    .facts dt {{ font-weight: 650; color: var(--muted); }}
    .facts dd {{ margin: 0 0 .6rem; }}
    .records {{ margin: .5rem 0 0; padding: 0; list-style: none; }}
    .records li {{ border-top: 1px solid var(--border); padding-block: .75rem; margin: 0; }}
    .records li:last-child {{ padding-bottom: 0; }}
    .record-info {{ display: flex; flex-wrap: wrap; gap: .2rem 1rem; color: var(--muted); }}
    .record-title {{ font-weight: 675; }}
    .date-form {{ display: flex; flex-wrap: wrap; align-items: end; gap: .6rem; margin-bottom: .75rem; }}
    .date-form button {{ margin: 0; }}
    .meter {{ background: #dee9e6; border-radius: 1rem; height: .45rem; overflow: hidden; margin-top: .45rem; }}
    .meter span {{ display: block; height: 100%; background: var(--accent); }}
    li + li {{ margin-top: .65rem; }}
    bdi, dd, code, .records li, [data-booking="quantity"], [data-booking="available"] {{ overflow-wrap: anywhere; }}
    bdi {{ white-space: pre-wrap; }}
  </style>
</head>
<body>
  <header><nav><a href="/" data-booking="home">Inventory bookings</a></nav></header>
  <main>
    <h1>{escape(title)}</h1>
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
    "form": "Submit one booking key and one quantity using the form.",
    "date": "Enter a valid Gregorian date (YYYY-MM-DD), or leave the date blank for undated bookings.",
    "key": "Enter a booking key.",
    "quantity": "Enter a whole number greater than zero for the quantity.",
    "cancelled": "That key belongs to a cancelled booking. Use a new key to make a new booking.",
    "conflict": (
        "That key is already bound. To retry, use the original quantity and, if choosing a resource, "
        "the original resource and date. For a new booking, use a new key."
    ),
    "stock": "There are not enough units available. Try a smaller quantity or retry when more units are available.",
    "customer": "The selected customer could not be found. Choose an existing customer or select No customer.",
    "customer-mismatch": "This key belongs to a booking with a different customer selection. Retry with the original customer or choose No customer to open the existing booking.",
    "creation": "The booking could not be created. Check your key and quantity and try again.",
}


def creation_refusal(reason: str) -> str:
    code = {
        "cancelled": "cancelled", "conflicting payload": "conflict", "insufficient stock": "stock",
        "unknown customer": "customer", "customer mismatch": "customer-mismatch",
    }
    return code.get(reason, "creation")


def _availability(available: int) -> str:
    return f'<p class="availability"><strong data-booking="available">{available}</strong> units available</p>'


def _operator_link() -> str:
    return f'<a href="{OPERATOR}" data-booking="operator">Inventory operations</a>'


def _catalog_link(day: str | None = None) -> str:
    return f'<a href="{_day_url(CATALOG, day)}" data-booking="catalog">Resource catalog</a>'


def _customers_link() -> str:
    return f'<a href="{CUSTOMERS}" data-booking="customers">Customers</a>'


def _resource_name(booking) -> str:
    name = booking.get("resource_name")
    return "Default inventory" if name is None else name


def _listing(bookings, *, title: str = "Active bookings") -> str:
    rows = []
    for booking in bookings:
        url = escape(booking_url(booking["id"]))
        resource = _text_fact("resource-name", _resource_name(booking))
        date_label = _date_fact(booking["booking_day"])
        rows.append(f'''<li data-booking="row">
          <a href="{url}" class="record-title" data-booking="open">{_key(booking['key'])}</a>
          <div class="record-info"><span><span data-booking="quantity">{booking['quantity']}</span> units held</span>
          <span>{resource}</span><span>{date_label}</span></div>
        </li>''')
    listing = '<ul class="records">' + "\n".join(rows) + "</ul>" if rows else "<p>No active bookings.</p>"
    return f'''<section class="card" data-booking="list">
      <h2>{title}</h2>
      {listing}
    </section>'''


def _error(message: str | None) -> str:
    return f'<p class="error" data-booking="error" role="alert">{escape(message)}</p>' if message else ""


def _notice(message: str | None) -> str:
    return f'<p class="notice" data-booking="notice" role="status">{escape(message)}</p>' if message else ""


def _customer_select(customers, selected: str) -> str:
    options = ['<option value="">No customer</option>']
    for customer in customers:
        identifier = customer["id"]
        label = customer["name"]
        if customer["contact"]:
            label += " · " + customer["contact"]
        selection = " selected" if selected == identifier else ""
        options.append(f'<option value="{identifier}"{selection}>{escape(label)}</option>')
    return f'''<label for="create-customer">Customer (optional)</label>
        <select id="create-customer" name="customer_id" data-booking="customer">{''.join(options)}</select>'''


def _create_form(
    url: str, title: str, query: str, customers, *, named: bool = False, day: str | None = None, draft=None
) -> str:
    fields = parse_qs(query)
    error = fields.get("error", [""])[0]
    draft = draft or {}
    selected = draft.get("customer_id", fields.get("customer", [""])[0])
    key = _attribute(draft.get("key", ""))
    quantity = _attribute(draft.get("quantity", ""))
    date_field = f'''<label for="create-date">Booking date (optional; blank means undated)</label>
        <input id="create-date" name="date" type="date" data-booking="date" value="{day or ''}">''' if named else ""
    retry_target = " and the original date (or leave it blank if undated)" if named else ""
    return f'''
    <section class="card" id="create-booking">
      <h2>{title}</h2>
      <p class="help" id="retry-help">Choose a key you can keep. To retry a booking, use the same key and original quantity{retry_target}.</p>
      {_error(_ERROR_MESSAGES.get(error))}
      <form method="post" action="{escape(_day_url(url, day))}" data-booking="create">
        <label for="create-key">Booking key</label>
        <input id="create-key" name="key" data-booking="key" type="text"
               required spellcheck="false" autocapitalize="none" aria-describedby="retry-help" value="{key}">
        <label for="create-quantity">Quantity</label>
        <input id="create-quantity" name="quantity" data-booking="quantity" type="text"
               required inputmode="numeric" pattern="[0-9]+" value="{quantity}">
        {date_field}
        {_customer_select(customers, selected)}
        <button type="submit">Create booking</button>
      </form>
    </section>'''


def overview(available, bookings, customers, *, query: str, draft=None) -> str:
    return _page("Book inventory", f'''
    <section class="card">
      <h2>Default inventory</h2>
      {_availability(available)}
      <div class="links">{_catalog_link()} {_customers_link()} {_operator_link()}</div>
    </section>
    <div class="grid">
      {_create_form(BOOKINGS, "Create a default inventory booking", query, customers, draft=draft)}
      {_listing(bookings, title="All active bookings")}
    </div>''')


def _date_picker(url: str, day: str | None) -> str:
    return f'''<form method="get" action="{url}" data-booking="date-view" class="date-form">
      <div><label for="view-date">Availability date (optional)</label>
      <input id="view-date" name="date" type="date" data-booking="date" value="{day or ''}"></div>
      <button type="submit">View availability</button>
    </form>
    <p><a href="{url}" data-booking="date-view" data-booking-value="undated">View undated availability</a></p>'''


def invalid_date(url: str) -> str:
    return _page("Invalid date", f'''
    {_error(_ERROR_MESSAGES["date"])}
    {_date_picker(url, None)}
    <p>{_catalog_link()}</p>''')


def catalog(resources, *, day: str | None, query: str) -> str:
    rows = []
    for resource in resources:
        url = _day_url(resource_url(resource["resource_id"]), day)
        name = _text_fact("resource-name", resource["name"])
        rows.append(f'''<li data-booking="resource-row">
          <a href="{url}" data-booking="resource-open">{name}</a>
          · Capacity: <span data-booking="capacity">{resource['capacity']}</span>
          · Available: <span data-booking="available">{resource['available']}</span>
        </li>''')
    listing = '<ul class="records">' + "\n".join(rows) + "</ul>" if rows else "<p>No named resources yet.</p>"
    message = {
        "error=form": "Submit one name and one capacity using the form.",
        "error=name": "Enter a name that is not blank.",
        "error=capacity": "Enter a whole number of units, zero or greater.",
    }.get(query)
    return _page("Resource catalog", f'''
    <p>Each named resource has its own inventory, separate from the default inventory.</p>
    <section class="card" data-booking="catalog">
      <h2>Named resources</h2>
      <p>Availability for: {_date_fact(day)}</p>
      {_date_picker(CATALOG, day)}
      {listing}
    </section>
    <section class="card">
      <h2>Add a resource</h2>
      {_error(message)}
      <form method="post" action="{CATALOG}" data-booking="add-resource">
        <label for="resource-name">Resource name</label>
        <input id="resource-name" name="name" type="text" data-booking="resource-name" required>
        <label for="capacity">Capacity in units</label>
        <input id="capacity" name="capacity" type="text" data-booking="capacity"
               inputmode="numeric" pattern="[0-9]+" required>
        <button type="submit">Add resource</button>
      </form>
    </section>''')


def resource_detail(identifier: str, name: str, available: int, bookings, customers, *, day: str | None,
                    query: str, draft=None) -> str:
    notice = _notice("Resource added.") if query == "result=added" else ""
    url = resource_url(identifier) + BOOKINGS
    # Keep the legacy undated resource summary separate from the booking-row facts.
    listing = (_listing(bookings, title=RESOURCE_LIST_TITLE) if day is not None else
               f'<p><a href="{url}" data-booking="list">{RESOURCE_LIST_TITLE}</a></p>')
    return _page("Resource details", f'''
    <p>{_catalog_link(day)}</p>
    {notice}
    <section data-booking="resource-details">
      <div class="card">
        <h2>{_text_fact("resource-name", name)}</h2>
        <p>Availability for {_date_fact(day)}</p>
        {_availability(available)}
        {listing if day is None else ''}
      </div>
      <div class="grid">
        {_create_form(url, "Create a booking for this resource", query, customers, named=True, day=day, draft=draft)}
        {listing if day is not None else ''}
      </div>
    </section>''')


def resource_listing(identifier: str, name: str, bookings) -> str:
    target = resource_url(identifier)
    return _page("Resource bookings", f'''
    <p><a href="{target}" data-booking="resource-open">{_text_fact("resource-name", name)}</a>
    · {_catalog_link()}</p>
    {_listing(bookings, title=RESOURCE_LIST_TITLE)}''')


def resource_not_found() -> str:
    return _page("Resource not found", f'''
    {_error("No resource matches this link. Choose a resource from the catalog to continue.")}
    <p>{_catalog_link()}</p>''')


def _customer_form(url: str, values, *, editing: bool, error: str | None) -> str:
    heading, button = ("Edit information", "Save changes") if editing else ("Add a customer", "Create customer")
    return f'''
    <section class="card">
      <h2>{heading}</h2>
      {_error(error)}
      <form method="post" action="{url}">
        <label for="customer-name">Name</label>
        <input id="customer-name" name="name" type="text" required value="{_attribute(values.get('name', ''))}">
        <label for="customer-contact">Contact details (optional)</label>
        <input id="customer-contact" name="contact" type="text" value="{_attribute(values.get('contact', ''))}"
               aria-describedby="contact-help">
        <p id="contact-help" class="help">Enter an email address or phone number.</p>
        <button type="submit">{button}</button>
      </form>
    </section>'''


def customers(records, *, draft=None, error: str | None = None) -> str:
    rows = []
    for customer in records:
        contact = f'<div class="muted">{_text_fact("contact", customer["contact"])}</div>' if customer["contact"] else ""
        rows.append(f'''<li>
          <a class="record-title" href="{customer_url(customer['id'])}">{_text_fact('customer-name', customer['name'])}</a>
          {contact}
        </li>''')
    listing = '<ul class="records">' + "\n".join(rows) + "</ul>" if rows else "<p>No customers yet.</p>"
    return _page("Customers", f'''
    <div class="grid">
      <section class="card" aria-label="Customer directory">{listing}</section>
      {_customer_form(CUSTOMERS, draft or {}, editing=False, error=error)}
    </div>''')


def customer_detail(customer, bookings, *, query: str, draft=None, error: str | None = None) -> str:
    identifier = customer["id"]
    name = _text_fact("customer-name", customer["name"])
    contact = _text_fact("contact", customer["contact"]) if customer["contact"] else "No contact details"
    message = {"result=added": "Customer created.", "result=updated": "Customer information saved."}.get(query)
    return _page("Customer profile", f'''
    <p>{_customers_link()}</p>
    {_notice(message)}
    <section class="card">
      <h2>{name}</h2>
      <p>{contact}</p>
      <p class="links"><a href="/?customer={identifier}#create-booking">Book from default inventory</a></p>
    </section>
    <div class="grid">
      {_listing(bookings, title="Active bookings for this customer")}
      {_customer_form(customer_url(identifier), customer if draft is None else draft, editing=True, error=error)}
    </div>''')


def customer_not_found() -> str:
    return _page("Customer not found", f'''
    {_error("No customer matches this link. Choose a customer from the directory.")}
    <p>{_customers_link()}</p>''')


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
    customer = "No customer"
    if booking["customer_id"] is not None:
        name = _text_fact("customer-name", booking["customer_name"])
        customer = f'<a href="{customer_url(booking["customer_id"])}">{name}</a>'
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
        "result=replayed": "This booking already existed. The submission kept its original customer association and made no change to the booking.",
        "result=cancelled": "Booking is cancelled. Its held units have been returned." if cancelled else "",
    }.get(query)
    return _page("Booking details", f'''
    {_notice(message)}
    {_management_feedback(query, BOOKING_ACTIONS)}
    <div class="grid">
    <section class="card" data-booking="details">
      <h2>Booking facts</h2>
      <dl class="facts">
        <dt>Booking ID</dt><dd data-booking="id">{escape(identifier)}</dd>
        <dt>Resource</dt><dd>{resource}</dd>
        <dt>Date</dt><dd>{_date_fact(booking['booking_day'])}</dd>
        <dt>Customer</dt><dd>{customer}</dd>
        <dt>Current key</dt><dd>{_key(booking['key'])}</dd>
        <dt>Status</dt><dd data-booking="status" data-booking-value="{status}">{status.capitalize()}</dd>
        <dt>{label}</dt><dd data-booking="quantity">{booking['quantity']}</dd>
      </dl>
      {cancel}
    </section>
    <section class="card" data-booking="history">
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
        return _error(message)
    if name == "result" and value in operations:
        return _notice(_MANAGEMENT_NOTICES[value])
    return ""


def _quantity_form(url: str, action: str) -> str:
    title, quantity_label, button = _QUANTITY_ACTIONS[action]
    return f'''
    <section class="card">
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


_REQUEST_HELP = '''<p id="request-help" class="help">Choose a new request key for each new request.
  To retry without applying it twice, use the same action, request key and quantity.</p>'''


def operator(available: int, *, query: str) -> str:
    return _page("Inventory operations", f'''
    {_management_feedback(query, STOCK_ACTIONS)}
    <section class="card">
      <h2>Default inventory</h2>
      {_availability(available)}
      <p>Restock or withdraw available units from this pool.</p>
      <div class="links">
        {_catalog_link()}
        <a href="{UTILIZATION}" data-booking="utilization">Resource utilization</a>
        <a href="{EXPORT}" download data-booking="export">Download full state</a>
        <a href="{EXPORT_GUIDE}">Export format</a>
      </div>
    </section>
    {_REQUEST_HELP}
    <div class="grid">
      {_quantity_form(OPERATOR, "restock")}
      {_quantity_form(OPERATOR, "withdraw")}
    </div>''')


def utilization(day: str | None, resources) -> str:
    rows = []
    for resource in resources:
        capacity = resource["capacity"]
        used = capacity - resource["available"]
        fill = used * 100 // capacity if capacity else 0
        name = _text_fact("resource-name", resource["name"])
        target = _day_url(resource_url(resource["resource_id"]), day)
        empty = " · No capacity" if capacity == 0 else " · Idle" if used == 0 else ""
        rows.append(f'''<li data-booking="resource-row">
          <a class="record-title" href="{target}" data-booking="resource-open">{name}</a>
          <div><strong data-booking="used">{used}</strong> of <span data-booking="capacity">{capacity}</span>
            units booked{empty}</div>
          <div class="meter" aria-hidden="true"><span style="width: {fill}%"></span></div>
        </li>''')
    if day is None:
        report = _error("Choose a valid calendar day to view utilization.")
    else:
        listing = '<ul class="records">' + "\n".join(rows) + "</ul>" if rows else "<p>No named resources yet.</p>"
        report = f'<h2>Booked units on {_date_fact(day)}</h2>{listing}'
    return _page("Resource utilization", f'''
    <p>{_operator_link()}</p>
    <section class="card">
      <form method="get" action="{UTILIZATION}" class="date-form" data-booking="date-view">
        <div><label for="report-date">Report date</label>
        <input id="report-date" name="date" type="date" data-booking="date" value="{day or ''}" required></div>
        <button type="submit">View utilization</button>
      </form>
      {report}
    </section>''')


def export_guide() -> str:
    return _page("Full-state export format", f'''
    <p class="links">{_operator_link()} <a href="{EXPORT}" download data-booking="export">Download full state</a></p>
    <section class="card">
      <h2>Decode the download</h2>
      <p>The download is one UTF-8 JSON object with <code>format</code> set to <code>inventory-bookings</code>
        and <code>version</code> set to <code>1</code>. It represents one committed snapshot.</p>
      <p>Read unit counts as exact integers. JSON string escapes preserve keys, including significant whitespace.
        Some operation keys accepted by the API may contain escaped unpaired UTF-16 surrogates. Use a decoder
        that preserves these escapes as string values.</p>
    </section>
    <section class="card">
      <h2>Inventory, people and bookings</h2>
      <ul>
        <li><code>inventory.default.remaining</code> is the available stock in the undated default pool.
          Its total is this value plus the held units of its active bookings.</li>
        <li><code>resources</code> lists every named resource with its <code>id</code>, <code>name</code>,
          <code>capacity</code> and <code>undated_remaining</code>. A named resource’s availability for a day
          is its capacity minus the quantities of its active bookings on that day.</li>
        <li><code>customers</code> lists every customer with their stable <code>id</code>, <code>name</code>
          and <code>contact</code>. Empty contact details are an empty string.</li>
        <li><code>bookings</code> lists every booking. Each has an <code>id</code>, <code>original_key</code>,
          <code>original_quantity</code>, current <code>key</code>, <code>quantity</code> and <code>status</code>.
          Quantity means units held for <code>active</code> bookings and units refunded for <code>cancelled</code>
          bookings. <code>resource_id</code> and <code>customer_id</code> refer to the corresponding collections.
          A null resource means the default pool, a null date means undated, and a null customer means unassigned.
          Dates are Gregorian days in <code>YYYY-MM-DD</code> form.</li>
        <li>Each booking’s <code>history</code> array is ordered by the recorded <code>sequence</code> across bookings.
          Its <code>operation</code>, <code>key</code> and <code>quantity</code> give the event, the current creation key
          and the resulting quantity at that event. A cancellation records the quantity refunded. History starts
          when the service began recording it, so some older operations may be absent from this array.</li>
        <li><code>bindings</code> maps every exact creation <code>key</code> to its <code>booking_id</code>, including
          transferred aliases and keys for cancelled bookings.</li>
      </ul>
    </section>
    <section class="card">
      <h2>Original operation receipts</h2>
      <p>Each record in <code>receipts</code> describes one successful operation. <code>operation</code> identifies
        it, <code>booking_id</code> refers to a booking or is null for a stock operation, and <code>request</code>
        gives its original inputs. <code>response</code> contains the original operation’s HTTP <code>status</code>
        and JSON <code>body</code>. For browser submissions, these fields give the result of the corresponding
        API operation.</p>
      <ul>
        <li><code>create</code> records the original key, quantity and pool and customer references
          (<code>resource_id</code>, <code>date</code>, <code>customer_id</code>), with the same null meanings
          as in bookings. Each first creation has one receipt. Aliases used for retries appear in bindings.</li>
        <li><code>release</code>, <code>extend</code>, <code>restock</code> and <code>withdraw</code> record
          their operation request key and quantity. Booking request keys are scoped to that booking and operation.
          Stock request keys are global within their operation.</li>
        <li><code>transfer</code> records <code>from_key</code> and <code>to_key</code> for the booking.
          <code>cancel</code> has a null request because the booking ID is its only input.</li>
      </ul>
      <p>Receipt bodies retain the key, quantity or stock count returned at the original operation, including for
        bookings that have since been cancelled. Failed attempts and duplicate retries have no entries.
        Collection order is unspecified except for each booking’s history.</p>
    </section>''')


def _booking_actions(booking) -> str:
    url = booking_url(booking["id"])
    stock_help = (
        f'<p>To add default stock for a top-up, open {_operator_link()}.</p>'
        if booking["resource_id"] is None else
        '<p>Top-ups use only this resource’s available units. Check the resource above for availability.</p>'
    )
    return f'''
    <section class="card">
    <h2>Manage this booking</h2>
    {_REQUEST_HELP}
    {stock_help}
    </section>
    <div class="grid">
    {_quantity_form(url, "release")}
    {_quantity_form(url, "extend")}
    <section class="card">
      <h2>Transfer the booking key</h2>
      <p>This changes the current key shown above. The old key stays bound to this booking.</p>
      <form method="post" action="{escape(url)}/transfer" data-booking="transfer">
        <input name="source" type="hidden" value="{_source_value(booking['key'])}">
        <label for="transfer-key">New booking key</label>
        <input id="transfer-key" name="to_key" data-booking="to-key" type="text"
               required spellcheck="false" autocapitalize="none">
        <button type="submit">Transfer key</button>
      </form>
    </section>
    </div>'''
