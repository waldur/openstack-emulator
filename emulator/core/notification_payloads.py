"""Bodies of the notifications, shaped like those of the real services.

The field lists follow notifications recorded from OpenStack 2024.1 (see
``tests/data/notifications-2024.1.json``). Fields the emulator has no value for
carry what an idle cloud sends, so that a consumer reading them does not fail.
"""

from datetime import datetime
from typing import Any

from emulator.core.models import Server, Volume, VolumeAttachment


def _isoformat(value: datetime | None) -> str | None:
    return value.replace(tzinfo=None).isoformat() if value else None


# The only notifications in which Nova lists the server's addresses.
EVENTS_WITH_ADDRESSES = {
    "compute.instance.create.end",
    "compute.instance.finish_resize.end",
    "compute.instance.resize.confirm.end",
}


def server_payload(server: Server, event_type: str, state: str | None = None) -> dict[str, Any]:
    """Nova's legacy ``compute.instance.*`` payload."""
    flavor = server.flavor_snapshot
    deleted_at = _isoformat(server.terminated_at) or ""
    payload: dict[str, Any] = {
        "tenant_id": server.tenant_id,
        "user_id": server.user_id,
        "instance_id": server.id,
        "display_name": server.name,
        "reservation_id": f"r-{server.id[:8]}",
        "hostname": server.name.lower(),
        "instance_type": flavor.get("original_name", ""),
        "instance_type_id": 1,
        "instance_flavor_id": server.flavor_id,
        "architecture": None,
        "memory_mb": flavor.get("ram", 0),
        "disk_gb": flavor.get("disk", 0) + flavor.get("ephemeral", 0),
        "vcpus": flavor.get("vcpus", 0),
        "root_gb": flavor.get("disk", 0),
        "ephemeral_gb": flavor.get("ephemeral", 0),
        "host": server.host,
        "node": server.host,
        "availability_zone": server.availability_zone,
        "cell_name": "",
        "created_at": f"{server.created.replace(tzinfo=None, microsecond=0)}+00:00",
        "terminated_at": deleted_at,
        "deleted_at": deleted_at,
        "launched_at": _isoformat(server.launched_at) or "",
        "image_ref_url": f"/images/{server.image_id}",
        "os_type": None,
        "kernel_id": "",
        "ramdisk_id": "",
        "state": state or server.vm_state,
        "state_description": server.task_state.value if server.task_state else "",
        "progress": "",
        "access_ip_v4": server.access_ipv4 or None,
        "access_ip_v6": server.access_ipv6 or None,
        "image_meta": {"base_image_ref": server.image_id},
        "metadata": server.metadata,
    }
    if event_type == "compute.instance.create.end":
        payload["message"] = "Success"
    if event_type in EVENTS_WITH_ADDRESSES:
        payload["fixed_ips"] = [
            {
                "address": address["addr"],
                "type": "fixed",
                "version": address["version"],
                "meta": {},
                "floating_ips": [],
                "label": label,
                "vif_mac": address.get("OS-EXT-IPS-MAC:mac_addr", ""),
            }
            for label, addresses in server.addresses.items()
            for address in addresses
        ]
    return payload


def _attachment_payload(attachment: VolumeAttachment) -> dict[str, Any]:
    attached_at = _isoformat(attachment.attached_at)
    return {
        "created_at": attached_at,
        "updated_at": attached_at,
        "deleted_at": None,
        "deleted": False,
        "id": attachment.id,
        "volume_id": attachment.volume_id,
        "instance_uuid": attachment.server_id,
        "attached_host": attachment.host_name,
        "mountpoint": attachment.device,
        "attach_time": attached_at,
        "detach_time": None,
        "attach_status": "attached",
        "attach_mode": "rw",
    }


def volume_payload(
    volume: Volume, volume_type_id: str | None, *, status: str | None = None
) -> dict[str, Any]:
    """Cinder's ``volume.*`` payload. It names the volume type by ID."""
    created_at = f"{volume.created_at.replace(tzinfo=None, microsecond=0).isoformat()}+00:00"
    return {
        "tenant_id": volume.project_id,
        "host": volume.host,
        "user_id": volume.user_id,
        "availability_zone": volume.availability_zone,
        "volume_id": volume.id,
        "volume_type": volume_type_id,
        "display_name": volume.name,
        "launched_at": created_at,
        "created_at": created_at,
        "status": status or volume.status.value,
        "snapshot_id": volume.snapshot_id,
        "size": volume.size,
        "replication_status": volume.replication_status,
        "replication_extended_status": None,
        "replication_driver_data": None,
        "metadata": [{"key": key, "value": value} for key, value in volume.metadata.items()],
        "volume_attachment": [_attachment_payload(a) for a in volume.attachments],
    }
