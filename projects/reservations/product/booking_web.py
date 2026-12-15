"""HTML views for the reservation service; no state is kept in the browser layer."""
from __future__ import annotations

import json
from html import escape
from urllib.parse import quote, unquote

BOOKINGS = "/bookings"


def booking_id(path: str) -> str | None:
    prefix = BOOKINGS + "/"
    if path.startswith(prefix):
        segment = path[len(prefix):]
        if segment and "/" not in segment:
            return unquote(segment)
    return None


def booking_url(identifier: str) -> str:
    return BOOKINGS + "/" + quote(identifier, safe="")


def _page(title: str, content: str) -> str:
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · Inventory bookings</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font: 1rem/1.5 system-ui, sans-serif; background: #f4f7fa; color: #152534; }}
    main, nav {{ margin: auto; max-width: 46rem; padding: 1rem; }}
    header {{ background: #142f43; }}
    header a {{ color: #fff; font-weight: 650; }}
    h1, h2 {{ line-height: 1.2; }}
    a {{ color: #075985; }}
    section {{ margin-block: 1rem; padding: 1rem; background: #fff; border: 1px solid #c7d5e0; border-radius: .5rem; }}
    section h2 {{ margin-top: 0; }}
    label {{ display: block; font-weight: 600; margin-top: .75rem; }}
    input, button {{ font: inherit; padding: .5rem .75rem; border-radius: .3rem; }}
    input {{ display: block; width: 100%; max-width: 26rem; border: 1px solid #637789; }}
    button {{ border: 1px solid transparent; background: #075985; color: #fff; cursor: pointer; }}
    form[data-booking="create"] button {{ margin-top: 1rem; }}
    :focus-visible {{ outline: 3px solid #936000; outline-offset: 3px; }}
    .error {{ color: #8b1e15; font-weight: 650; }}
    .facts {{ margin: 0; }}
    .facts dt {{ font-weight: 650; }}
    .facts dd {{ margin: 0 0 .5rem; }}
    li + li {{ margin-top: .65rem; }}
    bdi, dd, [data-booking="quantity"], [data-booking="available"] {{ overflow-wrap: anywhere; }}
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


def _key(value: str) -> str:
    # Make edge whitespace and control characters unambiguous in the visible key.
    # In HTML attributes a NUL cannot round-trip; for such keys show JSON notation.
    printable = value.isprintable()
    shown = value if printable and value == value.strip() else json.dumps(value, ensure_ascii=not printable)
    semantic = f' data-booking-value="{_attribute(value)}"' if "\0" not in value else ""
    return f'<bdi data-booking="key"{semantic}>{escape(shown)}</bdi>'


_ERROR_MESSAGES = {
    "error=form": "Submit one booking key and one quantity using the form.",
    "error=key": "Enter a booking key.",
    "error=quantity": "Enter a whole number greater than zero for the quantity.",
    "error=cancelled": "That key belongs to a cancelled booking. Use a new key to make a new booking.",
    "error=conflict": "That key is already bound. To retry, enter the original quantity, or use a new key.",
    "error=stock": "There are not enough units available. Try a smaller quantity or retry when more units are available.",
    "error=creation": "The booking could not be created. Check your key and quantity and try again.",
}


def creation_refusal_url(reason: str) -> str:
    code = {"cancelled": "cancelled", "conflicting payload": "conflict", "insufficient stock": "stock"}
    return "/?error=" + code.get(reason, "creation")


def overview(available, bookings, *, query: str) -> str:
    rows = []
    for booking in bookings:
        url = escape(booking_url(booking["id"]))
        rows.append(f'''<li data-booking="row">
          <a href="{url}" data-booking="open">{_key(booking['key'])}</a>
          · <span data-booking="quantity">{booking['quantity']}</span> held
        </li>''')
    listing = "<ul>" + "\n".join(rows) + "</ul>" if rows else "<p>No active bookings yet.</p>"
    error = _ERROR_MESSAGES.get(query)
    refusal = f'<p class="error" data-booking="error" role="alert">{escape(error)}</p>' if error else ""
    return _page("Book inventory", f'''
    <p><strong data-booking="available">{available}</strong> units available</p>
    <section>
      <h2>Create a booking</h2>
      <p id="retry-help">Choose a key you can keep. To retry a booking, use the same key and original quantity.</p>
      {refusal}
      <form method="post" action="{BOOKINGS}" data-booking="create">
        <label for="create-key">Booking key</label>
        <input id="create-key" name="key" data-booking="key" type="text"
               required spellcheck="false" autocapitalize="none" aria-describedby="retry-help">
        <label for="create-quantity">Quantity</label>
        <input id="create-quantity" name="quantity" data-booking="quantity" type="text"
               required inputmode="numeric" pattern="[0-9]+">
        <button type="submit">Create booking</button>
      </form>
    </section>
    <section data-booking="list">
      <h2>Active bookings</h2>
      {listing}
    </section>''')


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
    cancel = "" if cancelled else f'''
      <form method="post" action="{escape(booking_url(identifier))}/cancel" data-booking="cancel">
        <p>Cancelling returns all units held when the request is processed.</p>
        <button type="submit">Cancel this booking</button>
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
    <section data-booking="details">
      <h2>Booking facts</h2>
      <dl class="facts">
        <dt>Booking ID</dt><dd data-booking="id">{escape(identifier)}</dd>
        <dt>Current key</dt><dd>{_key(booking['key'])}</dd>
        <dt>Status</dt><dd data-booking="status" data-booking-value="{status}">{status.capitalize()}</dd>
        <dt>{label}</dt><dd data-booking="quantity">{booking['quantity']}</dd>
      </dl>
      {cancel}
    </section>
    <section data-booking="history">
      <h2>Booking history</h2>
      {timeline}
    </section>''')


def not_found() -> str:
    return _page("Booking not found", '''
    <p class="error" data-booking="error">No booking matches this link. Return to Inventory bookings to find an active booking.</p>''')
