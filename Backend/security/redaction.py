"""Hide network identifiers of equipment from non-admin users.

MAC and IP addresses identify devices to the IoT and action layers. Regular
users never need them (the UI only shows them to the admin), so API responses
built for non-admins leave them empty.
"""
from data import schemas


def public_objet(obj) -> schemas.ObjetResponse:
    """Serialize an Objet (ORM row or dict) without its MAC and IP address."""
    data = schemas.ObjetResponse.model_validate(obj)
    return data.model_copy(update={"mac_adresse": None, "ip_adress": None})
