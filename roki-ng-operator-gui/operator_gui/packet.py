"""Encode an operator protocol envelope without GUI dependencies."""

def envelope(kind, op, body, ident):
    packet = dict(kind=kind)
    if body is not None and body != {} and not (kind == 'response' and body == {'result': {}}):
        packet['body'] = body
    if kind in ('hello', 'welcome', 'request', 'response'):
        packet['id'] = ident
    if kind in ('request', 'event', 'sample'):
        packet['op'] = op
    return packet
