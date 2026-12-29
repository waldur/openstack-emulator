"""Status UI routes for displaying emulator state with authentication and management.

Provides a web interface to view the status of all services and objects
in the OpenStack emulator, with authentication support and CRUD operations.
"""

import html
from datetime import datetime, timezone
from typing import TypedDict

import httpx
from fastapi import APIRouter, Cookie, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from emulator.core.database import db
from emulator.core.exceptions import IpAddressGenerationFailureError, SecurityGroupInUseError
from emulator.core.models import (
    ImageVisibility,
    PowerState,
    ServerStatus,
)
from emulator.core.presets import PresetLoader
from emulator.core.scenario_manager import scenario_manager
from emulator.core.scenarios import ScenarioCategory
from emulator.core.simple_auth import validate_token_simple

router = APIRouter()


class ServiceInfo(TypedDict):
    port: int
    name: str


# Service configuration (must match emulator/__init__.py)
SERVICES: dict[str, ServiceInfo] = {
    "keystone": {"port": 5000, "name": "Identity"},
    "nova": {"port": 8774, "name": "Compute"},
    "cinder": {"port": 8776, "name": "Block Storage"},
    "glance": {"port": 9292, "name": "Image"},
    "neutron": {"port": 9696, "name": "Networking"},
    "octavia": {"port": 9876, "name": "Load Balancer"},
    "placement": {"port": 8778, "name": "Placement"},
    "swift": {"port": 8080, "name": "Object Storage"},
    "oidc": {"port": 5556, "name": "OpenID Provider"},
    "cloudkitty": {"port": 8889, "name": "Rating"},
    "scenarios": {"port": 8999, "name": "Scenarios"},
}


# Pydantic models for API requests
class LoginRequest(BaseModel):
    username: str
    password: str
    project_name: str | None = None


class ServerCreateRequest(BaseModel):
    name: str
    flavor_id: str
    image_id: str | None = None
    network_id: str | None = None


class VolumeCreateRequest(BaseModel):
    name: str
    size: int
    description: str | None = None
    volume_type: str | None = None


class VolumeTypeCreateRequest(BaseModel):
    name: str
    description: str | None = None
    is_public: bool = True


class NetworkCreateRequest(BaseModel):
    name: str
    admin_state_up: bool = True
    shared: bool = False
    external: bool = False


class SubnetCreateRequest(BaseModel):
    name: str
    network_id: str
    cidr: str
    ip_version: int = 4
    gateway_ip: str | None = None
    enable_dhcp: bool = True


class RouterCreateRequest(BaseModel):
    name: str
    admin_state_up: bool = True
    external_network_id: str | None = None


class FloatingIPCreateRequest(BaseModel):
    floating_network_id: str
    port_id: str | None = None


class SecurityGroupCreateRequest(BaseModel):
    name: str
    description: str | None = None


class ProjectCreateRequest(BaseModel):
    name: str
    description: str | None = None
    enabled: bool = True


class UserCreateRequest(BaseModel):
    name: str
    password: str
    email: str | None = None
    enabled: bool = True


class ImageCreateRequest(BaseModel):
    name: str
    disk_format: str = "qcow2"
    container_format: str = "bare"
    visibility: str = "public"


class KeypairCreateRequest(BaseModel):
    name: str
    public_key: str | None = None


class SnapshotCreateRequest(BaseModel):
    name: str
    volume_id: str
    description: str | None = None


# Octavia (Load Balancer) models
class LoadBalancerCreateRequest(BaseModel):
    name: str
    vip_subnet_id: str | None = None
    vip_network_id: str | None = None
    description: str | None = None
    admin_state_up: bool = True
    provider: str = "amphora"


class ListenerCreateRequest(BaseModel):
    name: str
    loadbalancer_id: str
    protocol: str = "HTTP"
    protocol_port: int = 80
    description: str | None = None
    admin_state_up: bool = True
    connection_limit: int = -1


class PoolCreateRequest(BaseModel):
    name: str
    protocol: str = "HTTP"
    lb_algorithm: str = "ROUND_ROBIN"
    loadbalancer_id: str | None = None
    listener_id: str | None = None
    description: str | None = None
    admin_state_up: bool = True


class PoolMemberCreateRequest(BaseModel):
    pool_id: str
    name: str | None = None
    address: str
    protocol_port: int = 80
    weight: int = 1
    subnet_id: str | None = None
    admin_state_up: bool = True


class HealthMonitorCreateRequest(BaseModel):
    pool_id: str
    type: str = "HTTP"
    delay: int = 5
    timeout: int = 5
    max_retries: int = 3
    name: str | None = None
    http_method: str = "GET"
    url_path: str = "/"
    expected_codes: str = "200"
    admin_state_up: bool = True


# CSS styles for the status page - Terminal/Geek aesthetic with Tailwind
CSS_STYLES = """
<script src="https://cdn.tailwindcss.com"></script>
<script>
tailwind.config = {
    theme: {
        extend: {
            colors: {
                terminal: {
                    bg: '#0a0a0f',
                    panel: '#0d1117',
                    border: '#1e3a5f',
                    green: '#00ff41',
                    cyan: '#00d4ff',
                    amber: '#ffb000',
                    red: '#ff3366',
                    purple: '#a855f7',
                    dim: '#4a5568',
                },
            },
            fontFamily: {
                mono: ['JetBrains Mono', 'Fira Code', 'Consolas', 'Monaco', 'monospace'],
            },
            animation: {
                'pulse-glow': 'pulse-glow 2s ease-in-out infinite',
                'scan': 'scan 8s linear infinite',
                'flicker': 'flicker 0.15s infinite',
                'typing': 'typing 3.5s steps(40, end)',
            },
            keyframes: {
                'pulse-glow': {
                    '0%, 100%': { opacity: '1', filter: 'brightness(1)' },
                    '50%': { opacity: '0.8', filter: 'brightness(1.2)' },
                },
                'scan': {
                    '0%': { transform: 'translateY(-100%)' },
                    '100%': { transform: 'translateY(100vh)' },
                },
                'flicker': {
                    '0%, 100%': { opacity: '1' },
                    '50%': { opacity: '0.98' },
                },
            },
        },
    },
}
</script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
    * {
        box-sizing: border-box;
        margin: 0;
        padding: 0;
    }
    body {
        font-family: 'JetBrains Mono', monospace;
        background: #0a0a0f;
        color: #e2e8f0;
        line-height: 1.6;
        position: relative;
        min-height: 100vh;
    }
    /* CRT Scanline effect */
    body::before {
        content: '';
        position: fixed;
        top: 0;
        left: 0;
        width: 100%;
        height: 100%;
        background: repeating-linear-gradient(
            0deg,
            rgba(0, 0, 0, 0.15),
            rgba(0, 0, 0, 0.15) 1px,
            transparent 1px,
            transparent 2px
        );
        pointer-events: none;
        z-index: 9999;
    }
    /* Glow effects */
    .glow-green { text-shadow: 0 0 10px #00ff41, 0 0 20px #00ff41, 0 0 30px #00ff41; }
    .glow-cyan { text-shadow: 0 0 10px #00d4ff, 0 0 20px #00d4ff; }
    .glow-amber { text-shadow: 0 0 10px #ffb000, 0 0 20px #ffb000; }
    .glow-red { text-shadow: 0 0 10px #ff3366, 0 0 20px #ff3366; }
    .box-glow-green { box-shadow: 0 0 15px rgba(0, 255, 65, 0.3), inset 0 0 15px rgba(0, 255, 65, 0.1); }
    .box-glow-cyan { box-shadow: 0 0 15px rgba(0, 212, 255, 0.3), inset 0 0 15px rgba(0, 212, 255, 0.1); }
    .box-glow-red { box-shadow: 0 0 15px rgba(255, 51, 102, 0.3), inset 0 0 15px rgba(255, 51, 102, 0.1); }
    /* Terminal decorations */
    .terminal-border {
        border: 1px solid #1e3a5f;
        position: relative;
    }
    .terminal-border::before {
        content: '';
        position: absolute;
        top: -1px;
        left: 10px;
        right: 10px;
        height: 1px;
        background: linear-gradient(90deg, transparent, #00ff41, transparent);
    }
    /* ASCII-style corners */
    .corner-decoration {
        position: relative;
    }
    .corner-decoration::before,
    .corner-decoration::after {
        position: absolute;
        color: #1e3a5f;
        font-size: 12px;
    }
    .corner-decoration::before {
        content: '╔';
        top: -8px;
        left: -8px;
    }
    .corner-decoration::after {
        content: '╝';
        bottom: -8px;
        right: -8px;
    }
    /* Table styles */
    table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.85rem;
    }
    th, td {
        text-align: left;
        padding: 12px 16px;
        border-bottom: 1px solid #1e3a5f;
    }
    th {
        background: rgba(0, 212, 255, 0.1);
        color: #00d4ff;
        font-weight: 600;
        text-transform: uppercase;
        font-size: 0.75rem;
        letter-spacing: 0.05em;
    }
    tr:hover {
        background: rgba(0, 255, 65, 0.05);
    }
    /* Status badges */
    .status-badge {
        padding: 4px 12px;
        border-radius: 4px;
        font-size: 0.75rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
    }
    .status-active, .status-available, .status-healthy {
        background: rgba(0, 255, 65, 0.2);
        color: #00ff41;
        border: 1px solid #00ff41;
    }
    .status-build, .status-creating {
        background: rgba(255, 176, 0, 0.2);
        color: #ffb000;
        border: 1px solid #ffb000;
    }
    .status-error, .status-failed {
        background: rgba(255, 51, 102, 0.2);
        color: #ff3366;
        border: 1px solid #ff3366;
    }
    .status-down, .status-shutoff {
        background: rgba(74, 85, 104, 0.3);
        color: #718096;
        border: 1px solid #4a5568;
    }
    /* Tabs */
    .tabs {
        display: flex;
        gap: 4px;
        margin-bottom: 20px;
        border-bottom: 1px solid #1e3a5f;
        padding-bottom: 0;
    }
    .tab {
        padding: 12px 24px;
        border: none;
        background: transparent;
        cursor: pointer;
        font-size: 0.85rem;
        color: #4a5568;
        font-family: 'JetBrains Mono', monospace;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        border-bottom: 2px solid transparent;
        transition: all 0.2s;
    }
    .tab:hover {
        color: #00d4ff;
        background: rgba(0, 212, 255, 0.1);
    }
    .tab.active {
        color: #00ff41;
        border-bottom-color: #00ff41;
        background: rgba(0, 255, 65, 0.1);
    }
    .tab-content {
        display: none;
    }
    .tab-content.active {
        display: block;
    }
    /* Buttons */
    .btn {
        font-family: 'JetBrains Mono', monospace;
        padding: 10px 20px;
        border: 1px solid;
        cursor: pointer;
        font-size: 0.85rem;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        transition: all 0.2s;
        background: transparent;
    }
    .btn-primary {
        color: #00d4ff;
        border-color: #00d4ff;
    }
    .btn-primary:hover {
        background: rgba(0, 212, 255, 0.2);
        box-shadow: 0 0 15px rgba(0, 212, 255, 0.4);
    }
    .btn-success {
        color: #00ff41;
        border-color: #00ff41;
    }
    .btn-success:hover {
        background: rgba(0, 255, 65, 0.2);
        box-shadow: 0 0 15px rgba(0, 255, 65, 0.4);
    }
    .btn-danger {
        color: #ff3366;
        border-color: #ff3366;
    }
    .btn-danger:hover {
        background: rgba(255, 51, 102, 0.2);
        box-shadow: 0 0 15px rgba(255, 51, 102, 0.4);
    }
    .btn-secondary {
        color: #718096;
        border-color: #4a5568;
    }
    .btn-secondary:hover {
        background: rgba(74, 85, 104, 0.3);
    }
    .btn-sm {
        padding: 6px 12px;
        font-size: 0.75rem;
    }
    /* Action buttons */
    .action-btns {
        display: flex;
        gap: 6px;
    }
    .action-btn {
        padding: 4px 10px;
        font-size: 0.7rem;
        cursor: pointer;
        border: 1px solid;
        background: transparent;
        font-family: 'JetBrains Mono', monospace;
        text-transform: uppercase;
        transition: all 0.2s;
    }
    .action-btn.edit {
        color: #00d4ff;
        border-color: #00d4ff;
    }
    .action-btn.edit:hover {
        background: rgba(0, 212, 255, 0.2);
    }
    .action-btn.delete {
        color: #ff3366;
        border-color: #ff3366;
    }
    .action-btn.delete:hover {
        background: rgba(255, 51, 102, 0.2);
    }
    /* Modal styles */
    .modal {
        display: none;
        position: fixed;
        top: 0;
        left: 0;
        width: 100%;
        height: 100%;
        background: rgba(0, 0, 0, 0.85);
        z-index: 1000;
        align-items: center;
        justify-content: center;
        backdrop-filter: blur(4px);
    }
    .modal.active {
        display: flex;
    }
    .modal-content {
        background: #0d1117;
        border: 1px solid #00d4ff;
        padding: 30px;
        width: 90%;
        max-width: 500px;
        max-height: 90vh;
        overflow-y: auto;
        box-shadow: 0 0 30px rgba(0, 212, 255, 0.3), inset 0 0 30px rgba(0, 212, 255, 0.05);
        position: relative;
    }
    .modal-content::before {
        content: '[ TERMINAL INPUT ]';
        position: absolute;
        top: -12px;
        left: 20px;
        background: #0d1117;
        padding: 0 10px;
        color: #00d4ff;
        font-size: 0.7rem;
        letter-spacing: 0.1em;
    }
    .modal-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 20px;
        padding-bottom: 15px;
        border-bottom: 1px solid #1e3a5f;
    }
    .modal-header h3 {
        font-size: 1rem;
        color: #00ff41;
        text-transform: uppercase;
        letter-spacing: 0.1em;
    }
    .modal-close {
        background: none;
        border: 1px solid #ff3366;
        font-size: 1.2rem;
        cursor: pointer;
        color: #ff3366;
        padding: 2px 8px;
        line-height: 1;
        transition: all 0.2s;
    }
    .modal-close:hover {
        background: rgba(255, 51, 102, 0.2);
        box-shadow: 0 0 10px rgba(255, 51, 102, 0.4);
    }
    /* Preview modal - larger and purple themed */
    .modal-content.preview-modal {
        max-width: 700px;
        border-color: #8957e5;
        box-shadow: 0 0 30px rgba(137, 87, 229, 0.3), inset 0 0 30px rgba(137, 87, 229, 0.05);
    }
    .modal-content.preview-modal::before {
        content: '[ PRESET PREVIEW ]';
        color: #8957e5;
    }
    .modal-content.preview-modal .modal-header {
        border-bottom-color: #8957e5;
    }
    .modal-content.preview-modal .modal-header h3 {
        color: #8957e5;
    }
    .preview-description {
        color: #8b949e;
        font-size: 0.9rem;
        margin-bottom: 20px;
        padding: 12px;
        background: rgba(137, 87, 229, 0.1);
        border-left: 3px solid #8957e5;
    }
    .preview-section {
        margin-bottom: 20px;
    }
    .preview-section-title {
        color: #00d4ff;
        font-size: 0.8rem;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        margin-bottom: 10px;
        display: flex;
        align-items: center;
        gap: 8px;
    }
    .preview-section-title::after {
        content: '';
        flex: 1;
        height: 1px;
        background: linear-gradient(to right, #1e3a5f, transparent);
    }
    .preview-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
        gap: 10px;
    }
    .preview-stat {
        background: rgba(0, 0, 0, 0.3);
        border: 1px solid #1e3a5f;
        padding: 12px;
        text-align: center;
    }
    .preview-stat-value {
        font-size: 1.5rem;
        font-weight: bold;
        color: #00ff41;
    }
    .preview-stat-label {
        font-size: 0.7rem;
        color: #4a5568;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        margin-top: 4px;
    }
    .preview-actions {
        display: flex;
        gap: 12px;
        margin-top: 24px;
        padding-top: 20px;
        border-top: 1px solid #1e3a5f;
    }
    /* Pagination styles */
    .paginated-table {
        position: relative;
    }
    .pagination-controls {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-top: 16px;
        padding: 12px 16px;
        background: rgba(0, 0, 0, 0.3);
        border: 1px solid #1e3a5f;
        border-top: none;
    }
    .pagination-info {
        color: #4a5568;
        font-size: 0.8rem;
    }
    .pagination-info span {
        color: #00d4ff;
    }
    .pagination-buttons {
        display: flex;
        gap: 8px;
        align-items: center;
    }
    .pagination-btn {
        padding: 6px 12px;
        background: rgba(0, 212, 255, 0.1);
        border: 1px solid #1e3a5f;
        color: #00d4ff;
        font-size: 0.75rem;
        cursor: pointer;
        transition: all 0.2s;
    }
    .pagination-btn:hover:not(:disabled) {
        background: rgba(0, 212, 255, 0.2);
        border-color: #00d4ff;
    }
    .pagination-btn:disabled {
        opacity: 0.3;
        cursor: not-allowed;
    }
    .pagination-btn.active {
        background: #00d4ff;
        color: #0a0a0f;
        border-color: #00d4ff;
    }
    .page-size-select {
        padding: 4px 8px;
        background: rgba(0, 0, 0, 0.5);
        border: 1px solid #1e3a5f;
        color: #00d4ff;
        font-size: 0.75rem;
        cursor: pointer;
    }
    .page-size-select:focus {
        outline: none;
        border-color: #00d4ff;
    }
    /* Form styles */
    .form-group {
        margin-bottom: 20px;
    }
    .form-group label {
        display: block;
        margin-bottom: 8px;
        color: #00d4ff;
        font-size: 0.8rem;
        text-transform: uppercase;
        letter-spacing: 0.05em;
    }
    .form-group input, .form-group select, .form-group textarea {
        width: 100%;
        padding: 12px 14px;
        background: rgba(0, 0, 0, 0.5);
        border: 1px solid #1e3a5f;
        color: #e2e8f0;
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.9rem;
        transition: all 0.2s;
    }
    .form-group input:focus, .form-group select:focus, .form-group textarea:focus {
        outline: none;
        border-color: #00ff41;
        box-shadow: 0 0 10px rgba(0, 255, 65, 0.3);
    }
    .form-group input::placeholder {
        color: #4a5568;
    }
    .form-group input[type="checkbox"] {
        width: auto;
        margin-right: 10px;
        accent-color: #00ff41;
    }
    .form-group .checkbox-label {
        display: flex;
        align-items: center;
        cursor: pointer;
        color: #e2e8f0;
    }
    .form-group select {
        cursor: pointer;
    }
    .form-group select option {
        background: #0d1117;
        color: #e2e8f0;
    }
    .form-actions {
        display: flex;
        gap: 12px;
        justify-content: flex-end;
        margin-top: 25px;
        padding-top: 20px;
        border-top: 1px solid #1e3a5f;
    }
    .form-error {
        background: rgba(255, 51, 102, 0.2);
        color: #ff3366;
        padding: 12px 15px;
        border: 1px solid #ff3366;
        margin-bottom: 15px;
        font-size: 0.85rem;
    }
    .form-success {
        background: rgba(0, 255, 65, 0.2);
        color: #00ff41;
        padding: 12px 15px;
        border: 1px solid #00ff41;
        margin-bottom: 15px;
        font-size: 0.85rem;
    }
    /* Toast notifications */
    .toast-container {
        position: fixed;
        top: 20px;
        right: 20px;
        z-index: 2000;
    }
    .toast {
        background: #0d1117;
        color: #e2e8f0;
        padding: 15px 20px;
        border: 1px solid #1e3a5f;
        margin-bottom: 10px;
        font-size: 0.85rem;
        animation: slideIn 0.3s ease;
    }
    .toast.success {
        border-color: #00ff41;
        color: #00ff41;
        box-shadow: 0 0 15px rgba(0, 255, 65, 0.3);
    }
    .toast.error {
        border-color: #ff3366;
        color: #ff3366;
        box-shadow: 0 0 15px rgba(255, 51, 102, 0.3);
    }
    @keyframes slideIn {
        from {
            transform: translateX(100%);
            opacity: 0;
        }
        to {
            transform: translateX(0);
            opacity: 1;
        }
    }
    /* Scrollbar */
    ::-webkit-scrollbar {
        width: 8px;
        height: 8px;
    }
    ::-webkit-scrollbar-track {
        background: #0a0a0f;
    }
    ::-webkit-scrollbar-thumb {
        background: #1e3a5f;
        border-radius: 4px;
    }
    ::-webkit-scrollbar-thumb:hover {
        background: #00d4ff;
    }
    /* Utility classes for terminal elements */
    .terminal-prompt::before {
        content: '>';
        color: #00ff41;
        margin-right: 8px;
    }
    .blinking-cursor::after {
        content: '_';
        animation: blink 1s step-end infinite;
    }
    @keyframes blink {
        50% { opacity: 0; }
    }
    /* UUID styling with tooltip */
    .uuid {
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.8rem;
        color: #a855f7;
        cursor: pointer;
        position: relative;
    }
    .uuid:hover {
        color: #c084fc;
    }
    .uuid-value {
        position: relative;
        display: inline-block;
    }
    .uuid-value::after {
        content: attr(data-full);
        position: absolute;
        bottom: 100%;
        left: 0;
        background: #0d1117;
        border: 1px solid #00d4ff;
        color: #00ff41;
        padding: 8px 12px;
        font-size: 0.75rem;
        white-space: nowrap;
        opacity: 0;
        visibility: hidden;
        transition: opacity 0.2s, visibility 0.2s;
        z-index: 1000;
        box-shadow: 0 0 15px rgba(0, 212, 255, 0.3);
        margin-bottom: 5px;
    }
    .uuid-value:hover::after {
        opacity: 1;
        visibility: visible;
    }
    /* Click to copy feedback */
    .uuid-value.copied::after {
        content: 'Copied!';
        background: #00ff41;
        color: #0a0a0f;
        border-color: #00ff41;
    }
    /* Clickable service cards */
    .service-card-link {
        cursor: pointer;
        transition: transform 0.2s;
    }
    .service-card-link:hover {
        transform: translateY(-2px);
    }
    /* Scenario styles */
    .scenario-warning {
        background: linear-gradient(135deg, #f97316 0%, #ea580c 100%);
        color: white;
        padding: 12px 20px;
        border-radius: 8px;
        margin-bottom: 20px;
        display: flex;
        align-items: center;
        gap: 10px;
        animation: pulse 2s infinite;
    }
    @keyframes pulse {
        0%, 100% { opacity: 1; }
        50% { opacity: 0.85; }
    }
    .scenario-card {
        background: #161b22;
        padding: 15px;
        margin-bottom: 10px;
        border: 1px solid #1e3a5f;
        display: flex;
        justify-content: space-between;
        align-items: center;
    }
    .scenario-card:hover {
        border-color: #2d4a6f;
    }
    .scenario-card.active {
        border-color: #f97316;
        background: rgba(249, 115, 22, 0.1);
    }
    .scenario-card .scenario-info h4 {
        margin: 0 0 5px 0;
        font-size: 0.95rem;
        color: #e6edf3;
    }
    .scenario-card .scenario-info p {
        margin: 0;
        font-size: 0.85rem;
        color: #8b949e;
    }
    .scenario-toggle {
        position: relative;
        width: 50px;
        height: 26px;
        background: #30363d;
        border-radius: 13px;
        cursor: pointer;
        transition: background 0.3s;
        flex-shrink: 0;
    }
    .scenario-toggle.active {
        background: #f97316;
    }
    .scenario-toggle::after {
        content: '';
        position: absolute;
        top: 3px;
        left: 3px;
        width: 20px;
        height: 20px;
        background: #e6edf3;
        border-radius: 50%;
        transition: transform 0.3s;
    }
    .scenario-toggle.active::after {
        transform: translateX(24px);
    }
    .scenario-category {
        margin-bottom: 25px;
    }
    .scenario-category h4 {
        color: #f97316;
        font-size: 0.9rem;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        margin-bottom: 12px;
        padding-bottom: 8px;
        border-bottom: 1px solid #1e3a5f;
    }
    .load-slider-container {
        background: #161b22;
        padding: 20px;
        border: 1px solid #1e3a5f;
        margin-bottom: 20px;
    }
    .load-slider-container h4 {
        margin: 0 0 15px 0;
        color: #00d4ff;
    }
    .load-slider {
        width: 100%;
        height: 8px;
        border-radius: 4px;
        background: #30363d;
        outline: none;
        -webkit-appearance: none;
    }
    .load-slider::-webkit-slider-thumb {
        -webkit-appearance: none;
        width: 20px;
        height: 20px;
        border-radius: 50%;
        background: #f97316;
        cursor: pointer;
    }
    .load-value {
        text-align: center;
        font-size: 1.5rem;
        font-weight: bold;
        color: #f97316;
        margin-top: 10px;
    }
    .scenario-stats {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
        gap: 15px;
        margin-top: 20px;
    }
    .stat-card {
        background: #161b22;
        padding: 15px;
        border: 1px solid #1e3a5f;
        text-align: center;
    }
    .stat-card .stat-value {
        font-size: 1.5rem;
        font-weight: bold;
        color: #00ff41;
    }
    .stat-card .stat-label {
        font-size: 0.8rem;
        color: #8b949e;
        margin-top: 5px;
    }
</style>
"""

# JavaScript for interactivity
JS_SCRIPT = """
<script>
    // Pagination state management
    const paginationState = {};

    function initPagination(tableId, defaultPageSize = 10) {
        const container = document.getElementById(tableId);
        if (!container) return;

        const table = container.querySelector('table');
        if (!table) return;

        const tbody = table.querySelector('tbody');
        if (!tbody) return;

        const rows = Array.from(tbody.querySelectorAll('tr'));
        const totalRows = rows.length;

        // Only paginate if there are more rows than default page size
        if (totalRows <= defaultPageSize) {
            // Hide pagination controls if not enough rows
            const controls = container.querySelector('.pagination-controls');
            if (controls) controls.style.display = 'none';
            return;
        }

        // Initialize state
        paginationState[tableId] = {
            currentPage: 1,
            pageSize: defaultPageSize,
            totalRows: totalRows,
            rows: rows
        };

        updatePagination(tableId);
    }

    function updatePagination(tableId) {
        const state = paginationState[tableId];
        if (!state) return;

        const { currentPage, pageSize, totalRows, rows } = state;
        const totalPages = Math.ceil(totalRows / pageSize);
        const startIdx = (currentPage - 1) * pageSize;
        const endIdx = Math.min(startIdx + pageSize, totalRows);

        // Show/hide rows
        rows.forEach((row, idx) => {
            row.style.display = (idx >= startIdx && idx < endIdx) ? '' : 'none';
        });

        // Update info text
        const infoEl = document.querySelector('#' + tableId + ' .pagination-info');
        if (infoEl) {
            infoEl.innerHTML = 'Showing <span>' + (startIdx + 1) + '-' + endIdx + '</span> of <span>' + totalRows + '</span>';
        }

        // Update buttons
        const prevBtn = document.querySelector('#' + tableId + ' .pagination-prev');
        const nextBtn = document.querySelector('#' + tableId + ' .pagination-next');
        if (prevBtn) prevBtn.disabled = currentPage <= 1;
        if (nextBtn) nextBtn.disabled = currentPage >= totalPages;

        // Update page numbers
        updatePageNumbers(tableId, currentPage, totalPages);
    }

    function updatePageNumbers(tableId, currentPage, totalPages) {
        const numbersContainer = document.querySelector('#' + tableId + ' .page-numbers');
        if (!numbersContainer) return;

        let html = '';
        const maxVisible = 5;
        let startPage = Math.max(1, currentPage - Math.floor(maxVisible / 2));
        let endPage = Math.min(totalPages, startPage + maxVisible - 1);

        if (endPage - startPage < maxVisible - 1) {
            startPage = Math.max(1, endPage - maxVisible + 1);
        }

        if (startPage > 1) {
            html += '<button class="pagination-btn" onclick="goToPage(\\'' + tableId + '\\', 1)">1</button>';
            if (startPage > 2) html += '<span style="color: #4a5568;">...</span>';
        }

        for (let i = startPage; i <= endPage; i++) {
            const activeClass = i === currentPage ? ' active' : '';
            html += '<button class="pagination-btn' + activeClass + '" onclick="goToPage(\\'' + tableId + '\\', ' + i + ')">' + i + '</button>';
        }

        if (endPage < totalPages) {
            if (endPage < totalPages - 1) html += '<span style="color: #4a5568;">...</span>';
            html += '<button class="pagination-btn" onclick="goToPage(\\'' + tableId + '\\', ' + totalPages + ')">' + totalPages + '</button>';
        }

        numbersContainer.innerHTML = html;
    }

    function goToPage(tableId, page) {
        const state = paginationState[tableId];
        if (!state) return;

        const totalPages = Math.ceil(state.totalRows / state.pageSize);
        state.currentPage = Math.max(1, Math.min(page, totalPages));
        updatePagination(tableId);
    }

    function prevPage(tableId) {
        goToPage(tableId, (paginationState[tableId]?.currentPage || 1) - 1);
    }

    function nextPage(tableId) {
        goToPage(tableId, (paginationState[tableId]?.currentPage || 1) + 1);
    }

    function changePageSize(tableId, newSize) {
        const state = paginationState[tableId];
        if (!state) return;

        state.pageSize = parseInt(newSize);
        state.currentPage = 1;
        updatePagination(tableId);
    }

    // Initialize all paginated tables on page load
    document.addEventListener('DOMContentLoaded', function() {
        document.querySelectorAll('.paginated-table').forEach(container => {
            initPagination(container.id);
        });
    });

    // Tab switching with persistence
    function switchTab(tabName) {
        document.querySelectorAll('.tab-content').forEach(el => {
            el.classList.remove('active');
        });
        document.querySelectorAll('.tab').forEach(el => {
            el.classList.remove('active');
        });
        document.getElementById('tab-' + tabName).classList.add('active');
        document.querySelector('[data-tab="' + tabName + '"]').classList.add('active');
        // Save current tab to localStorage
        localStorage.setItem('openstack-emulator-tab', tabName);
    }

    // Restore saved tab on page load
    document.addEventListener('DOMContentLoaded', function() {
        const savedTab = localStorage.getItem('openstack-emulator-tab');
        if (savedTab && document.getElementById('tab-' + savedTab)) {
            switchTab(savedTab);
        }
    });

    // Copy UUID to clipboard
    function copyUuid(element) {
        const uuid = element.getAttribute('data-full');
        navigator.clipboard.writeText(uuid).then(() => {
            element.classList.add('copied');
            showToast('UUID copied to clipboard', 'success');
            setTimeout(() => {
                element.classList.remove('copied');
            }, 1500);
        }).catch(err => {
            // Fallback for older browsers
            const textArea = document.createElement('textarea');
            textArea.value = uuid;
            document.body.appendChild(textArea);
            textArea.select();
            document.execCommand('copy');
            document.body.removeChild(textArea);
            element.classList.add('copied');
            showToast('UUID copied to clipboard', 'success');
            setTimeout(() => {
                element.classList.remove('copied');
            }, 1500);
        });
    }

    // Modal functions
    function openModal(modalId) {
        document.getElementById(modalId).classList.add('active');
        document.body.style.overflow = 'hidden';
    }

    function closeModal(modalId) {
        document.getElementById(modalId).classList.remove('active');
        document.body.style.overflow = '';
        // Clear form errors
        const errorEl = document.querySelector('#' + modalId + ' .form-error');
        if (errorEl) errorEl.style.display = 'none';
    }

    // Close modal on backdrop click
    document.querySelectorAll('.modal').forEach(modal => {
        modal.addEventListener('click', (e) => {
            if (e.target === modal) {
                modal.classList.remove('active');
                document.body.style.overflow = '';
            }
        });
    });

    // Toast notifications
    function showToast(message, type = 'success') {
        const container = document.getElementById('toast-container');
        const toast = document.createElement('div');
        toast.className = 'toast ' + type;
        toast.textContent = message;
        container.appendChild(toast);
        setTimeout(() => {
            toast.remove();
        }, 4000);
    }

    // Login form submission
    async function handleLogin(event) {
        event.preventDefault();
        const form = event.target;
        const errorEl = document.getElementById('login-error');
        errorEl.style.display = 'none';

        const data = {
            username: form.username.value,
            password: form.password.value,
            project_name: form.project_name.value || null
        };

        try {
            const response = await fetch('/api/login', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });

            if (response.ok) {
                location.reload();
            } else {
                const result = await response.json();
                errorEl.textContent = result.detail || 'Login failed';
                errorEl.style.display = 'block';
            }
        } catch (error) {
            errorEl.textContent = 'Network error. Please try again.';
            errorEl.style.display = 'block';
        }
    }

    // Logout
    async function handleLogout() {
        try {
            await fetch('/api/logout', { method: 'POST' });
            location.reload();
        } catch (error) {
            showToast('Logout failed', 'error');
        }
    }

    // Generic resource creation
    async function createResource(resourceType, formId, modalId) {
        const form = document.getElementById(formId);
        const errorEl = document.querySelector('#' + modalId + ' .form-error');
        if (errorEl) errorEl.style.display = 'none';

        const formData = new FormData(form);
        const data = {};
        formData.forEach((value, key) => {
            if (value !== '') {
                // Handle checkboxes and numbers
                if (form.elements[key].type === 'checkbox') {
                    data[key] = form.elements[key].checked;
                } else if (form.elements[key].type === 'number') {
                    data[key] = parseInt(value, 10);
                } else {
                    data[key] = value;
                }
            }
        });

        try {
            const response = await fetch('/api/' + resourceType, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });

            if (response.ok) {
                closeModal(modalId);
                showToast(resourceType.slice(0, -1).charAt(0).toUpperCase() + resourceType.slice(0, -1).slice(1) + ' created successfully');
                setTimeout(() => location.reload(), 1000);
            } else {
                const result = await response.json();
                if (errorEl) {
                    errorEl.textContent = result.detail || 'Creation failed';
                    errorEl.style.display = 'block';
                } else {
                    showToast(result.detail || 'Creation failed', 'error');
                }
            }
        } catch (error) {
            if (errorEl) {
                errorEl.textContent = 'Network error. Please try again.';
                errorEl.style.display = 'block';
            } else {
                showToast('Network error', 'error');
            }
        }
    }

    // Generic resource deletion
    async function deleteResource(resourceType, resourceId, resourceName) {
        if (!confirm('Are you sure you want to delete "' + resourceName + '"?')) {
            return;
        }

        try {
            const response = await fetch('/api/' + resourceType + '/' + resourceId, {
                method: 'DELETE'
            });

            if (response.ok) {
                showToast('Deleted successfully');
                setTimeout(() => location.reload(), 1000);
            } else {
                const result = await response.json();
                showToast(result.detail || 'Deletion failed', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    // Server actions
    async function serverAction(serverId, action) {
        try {
            const response = await fetch('/api/servers/' + serverId + '/action', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: action })
            });

            if (response.ok) {
                showToast('Action "' + action + '" executed');
                setTimeout(() => location.reload(), 1000);
            } else {
                const result = await response.json();
                showToast(result.detail || 'Action failed', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    // Scenario management functions
    async function toggleScenario(scenarioId, isActive) {
        const action = isActive ? 'disable' : 'enable';
        try {
            const response = await fetch('/api/scenarios/' + scenarioId + '/' + action, {
                method: 'POST'
            });
            if (response.ok) {
                showToast('Scenario ' + (isActive ? 'disabled' : 'enabled'));
                setTimeout(() => location.reload(), 500);
            } else {
                const result = await response.json();
                showToast(result.detail || 'Failed to toggle scenario', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    let loadLevelTimeout = null;
    function updateLoadDisplay(level) {
        // Calculate delay range based on level (matches API logic)
        const minDelay = Math.round(level * 20);  // 0-2000ms
        const maxDelay = Math.round(level * 100); // 0-10000ms
        const display = level == 0 ? 'No delay' : minDelay + '-' + maxDelay + 'ms';
        document.getElementById('load-value').textContent = display;
    }
    function setLoadLevel(level) {
        updateLoadDisplay(level);
        // Debounce the API call - only fire after 300ms of no movement
        if (loadLevelTimeout) clearTimeout(loadLevelTimeout);
        loadLevelTimeout = setTimeout(async () => {
            try {
                const response = await fetch('/api/scenarios/load', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ level: parseInt(level) })
                });
                if (response.ok && level > 0) {
                    const minDelay = Math.round(level * 20);
                    const maxDelay = Math.round(level * 100);
                    showToast('Injecting ' + minDelay + '-' + maxDelay + 'ms delay');
                } else if (response.ok && level == 0) {
                    showToast('Load injection disabled');
                }
            } catch (error) {
                console.error('Failed to set load level:', error);
            }
        }, 300);
    }

    async function resetAllScenarios() {
        if (!confirm('Are you sure you want to disable all scenarios?')) {
            return;
        }
        try {
            const response = await fetch('/api/scenarios/reset', {
                method: 'POST'
            });
            if (response.ok) {
                showToast('All scenarios disabled');
                setTimeout(() => location.reload(), 500);
            } else {
                showToast('Failed to reset scenarios', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    async function applyPreset(presetName) {
        try {
            const response = await fetch('/api/scenarios/preset/' + presetName, {
                method: 'POST'
            });
            if (response.ok) {
                showToast('Preset "' + presetName + '" applied');
                setTimeout(() => location.reload(), 500);
            } else {
                const result = await response.json();
                showToast(result.detail || 'Failed to apply preset', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    // Resource preset management functions
    async function loadResourcePreset(presetName) {
        if (!confirm('Load resource preset "' + presetName + '"? This will create resources in the emulator.')) {
            return;
        }
        try {
            showToast('Loading preset "' + presetName + '"...');
            const response = await fetch('/api/resource-presets/' + presetName, {
                method: 'POST'
            });
            const result = await response.json();
            if (response.ok) {
                showToast('Preset loaded: ' + result.total_resources + ' resources created');
                setTimeout(() => location.reload(), 1000);
            } else {
                showToast(result.detail?.message || 'Failed to load preset', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    async function previewResourcePreset(presetName) {
        try {
            const response = await fetch('/api/resource-presets/' + presetName + '/preview');
            const result = await response.json();
            if (response.ok) {
                // Build resource stats grid
                let statsHtml = '';
                const resourceLabels = {
                    'projects': 'Projects',
                    'images': 'Images',
                    'networks': 'Networks',
                    'subnets': 'Subnets',
                    'routers': 'Routers',
                    'security_groups': 'Security Groups',
                    'servers': 'Servers',
                    'keypairs': 'Keypairs',
                    'volumes': 'Volumes',
                    'snapshots': 'Snapshots',
                    'load_balancers': 'Load Balancers'
                };

                let totalResources = 0;
                for (const [key, value] of Object.entries(result.resource_counts)) {
                    if (value > 0) {
                        totalResources += value;
                        const label = resourceLabels[key] || key;
                        statsHtml += '<div class="preview-stat"><div class="preview-stat-value">' + value + '</div><div class="preview-stat-label">' + label + '</div></div>';
                    }
                }

                // Update modal content
                document.getElementById('preview-preset-name').textContent = result.preset_name;
                document.getElementById('preview-description').textContent = result.description || 'No description available';
                document.getElementById('preview-total').textContent = totalResources;
                document.getElementById('preview-stats').innerHTML = statsHtml || '<p style="color: #4a5568; text-align: center;">No resources defined in this preset</p>';
                document.getElementById('preview-load-btn').onclick = function() {
                    closeModal('preset-preview-modal');
                    loadResourcePreset(presetName);
                };

                // Show modal
                openModal('preset-preview-modal');
            } else {
                showToast('Failed to preview preset', 'error');
            }
        } catch (error) {
            showToast('Network error', 'error');
        }
    }

    // Auto-refresh every 30 seconds (only if no modal is open)
    setTimeout(function() {
        if (!document.querySelector('.modal.active')) {
            location.reload();
        }
    }, 30000);
</script>
"""


async def check_service_health(host: str, port: int) -> bool:
    """Check if a service is healthy by calling its health endpoint."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"http://{host}:{port}/health")
            return bool(response.status_code == 200)
    except Exception:
        return False


def get_status_class(status: str) -> str:
    """Get CSS class for a status value."""
    status_lower = status.lower()
    if status_lower in ("active", "available", "healthy", "up"):
        return "status-active"
    elif status_lower in ("build", "creating", "pending"):
        return "status-build"
    elif status_lower in ("error", "failed"):
        return "status-error"
    elif status_lower in ("down", "shutoff", "deleted"):
        return "status-down"
    return ""


def get_current_user(auth_token: str | None) -> dict | None:
    """Get current user from auth token."""
    if not auth_token:
        return None
    try:
        token = validate_token_simple(auth_token, "Status UI")
        return {
            "id": token.user_id,
            "name": token.user_name,
            "project_id": token.project_id,
            "project_name": token.project_name,
        }
    except HTTPException:
        return None  # Token invalid


def build_project_map() -> dict[str, str]:
    """Build a mapping of project IDs to project names."""
    projects = db.list_projects()
    return {p.id: p.name for p in projects}


def format_project_cell(project_id: str | None, project_map: dict[str, str]) -> str:
    """Format a project cell with name lookup and tooltip for unknown projects."""
    if not project_id:
        return "-"
    project_name = project_map.get(project_id)
    if project_name:
        # Known project - show full name with tooltip showing project ID
        return f'<span title="{project_id}">{project_name}</span>'
    else:
        # Unknown project - show truncated ID with tooltip showing full ID
        if len(project_id) > 13:
            return f'<span class="uuid-value" title="{project_id}">{project_id[:13]}...</span>'
        return f'<span title="{project_id}">{project_id}</span>'


def wrap_table_with_pagination(table_html: str, table_id: str, total_count: int) -> str:
    """Wrap a table with pagination controls.

    Args:
        table_html: The rendered table HTML
        table_id: Unique ID for this table (used for pagination state)
        total_count: Total number of rows in the table

    Returns:
        HTML with pagination controls wrapped around the table
    """
    if total_count == 0:
        return table_html

    return f"""
    <div id="{table_id}" class="paginated-table">
        {table_html}
        <div class="pagination-controls">
            <div class="pagination-info">
                Showing <span>1-{min(10, total_count)}</span> of <span>{total_count}</span>
            </div>
            <div class="pagination-buttons">
                <span style="color: #4a5568; font-size: 0.75rem; margin-right: 8px;">Rows:</span>
                <select class="page-size-select" onchange="changePageSize('{table_id}', this.value)">
                    <option value="10">10</option>
                    <option value="25">25</option>
                    <option value="50">50</option>
                    <option value="100">100</option>
                </select>
                <button class="pagination-btn pagination-prev" onclick="prevPage('{table_id}')" disabled>◀ Prev</button>
                <div class="page-numbers" style="display: flex; gap: 4px;"></div>
                <button class="pagination-btn pagination-next" onclick="nextPage('{table_id}')">Next ▶</button>
            </div>
        </div>
    </div>
    """


def render_servers_table(
    servers: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the servers table HTML."""
    if not servers:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO SERVERS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for server in servers:
        status = server.api_status
        status_class = get_status_class(status)
        created = getattr(server, "created", None)
        created_str = created.strftime("%Y-%m-%d %H:%M:%S") if created else "-"
        # Nova uses tenant_id instead of project_id
        project_id = getattr(server, "tenant_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn edit" onclick="serverAction('{server.id}', 'start')" title="Start">Start</button>
                <button class="action-btn edit" onclick="serverAction('{server.id}', 'stop')" title="Stop">Stop</button>
                <button class="action-btn delete" onclick="deleteResource('servers', '{server.id}', '{server.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{server.id}" onclick="copyUuid(this)">{server.id[:13]}...</span></td>
            <td>{server.name}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{server.flavor_id}</td>
            <td>{project_cell}</td>
            <td>{created_str}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>Flavor</th>
                <th>Project</th>
                <th>Created</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "servers-table", len(servers))


def render_volumes_table(
    volumes: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the volumes table HTML."""
    if not volumes:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO VOLUMES FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for volume in volumes:
        status = volume.status.value if hasattr(volume.status, "value") else str(volume.status)
        status_class = get_status_class(status)
        project_id = getattr(volume, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('volumes', '{volume.id}', '{volume.name or volume.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{volume.id}" onclick="copyUuid(this)">{volume.id[:13]}...</span></td>
            <td>{volume.name or "-"}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{volume.size} GB</td>
            <td>{volume.volume_type or "default"}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>Size</th>
                <th>Type</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "volumes-table", len(volumes))


def render_images_table(
    images: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the images table HTML."""
    if not images:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO IMAGES FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for image in images:
        status = image.status.value if hasattr(image.status, "value") else str(image.status)
        status_class = get_status_class(status)
        visibility = (
            image.visibility.value if hasattr(image.visibility, "value") else str(image.visibility)
        )
        size_mb = (image.size or 0) // (1024 * 1024)
        # Glance uses owner instead of project_id
        owner_id = getattr(image, "owner", None) or ""
        owner_cell = format_project_cell(owner_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('images', '{image.id}', '{image.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{image.id}" onclick="copyUuid(this)">{image.id[:13]}...</span></td>
            <td>{image.name}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{visibility}</td>
            <td>{size_mb} MB</td>
            <td>{owner_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>Visibility</th>
                <th>Size</th>
                <th>Owner</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "images-table", len(images))


def render_networks_table(
    networks: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the networks table HTML."""
    if not networks:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO NETWORKS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for network in networks:
        status = network.status.value if hasattr(network.status, "value") else str(network.status)
        status_class = get_status_class(status)
        external = "Yes" if network.external else "No"
        project_id = getattr(network, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('networks', '{network.id}', '{network.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{network.id}" onclick="copyUuid(this)">{network.id[:13]}...</span></td>
            <td>{network.name}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{external}</td>
            <td>{"Yes" if network.shared else "No"}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>External</th>
                <th>Shared</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "networks-table", len(networks))


def render_subnets_table(
    subnets: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the subnets table HTML."""
    if not subnets:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO SUBNETS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for subnet in subnets:
        project_id = getattr(subnet, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('subnets', '{subnet.id}', '{subnet.name or subnet.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{subnet.id}" onclick="copyUuid(this)">{subnet.id[:13]}...</span></td>
            <td>{subnet.name or "-"}</td>
            <td>{subnet.cidr}</td>
            <td>{subnet.gateway_ip or "-"}</td>
            <td>{"Yes" if subnet.enable_dhcp else "No"}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>CIDR</th>
                <th>Gateway</th>
                <th>DHCP</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "subnets-table", len(subnets))


def render_ports_table(
    ports: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the ports table HTML."""
    if not ports:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO PORTS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for port in ports:
        status = port.status.value if hasattr(port.status, "value") else str(port.status)
        status_class = get_status_class(status)
        fixed_ips = ", ".join([ip.ip_address for ip in port.fixed_ips]) if port.fixed_ips else "-"
        project_id = getattr(port, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('ports', '{port.id}', '{port.name or port.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{port.id}" onclick="copyUuid(this)">{port.id[:13]}...</span></td>
            <td>{port.name or "-"}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{port.mac_address}</td>
            <td>{fixed_ips}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>MAC Address</th>
                <th>Fixed IPs</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "ports-table", len(ports))


def render_routers_table(
    routers: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the routers table HTML."""
    if not routers:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO ROUTERS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for router in routers:
        status = router.status.value if hasattr(router.status, "value") else str(router.status)
        status_class = get_status_class(status)
        ext_gateway = "Yes" if router.external_gateway_info else "No"
        project_id = getattr(router, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('routers', '{router.id}', '{router.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{router.id}" onclick="copyUuid(this)">{router.id[:13]}...</span></td>
            <td>{router.name}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{"Yes" if router.admin_state_up else "No"}</td>
            <td>{ext_gateway}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>Admin State</th>
                <th>External Gateway</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "routers-table", len(routers))


def render_floating_ips_table(
    floating_ips: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the floating IPs table HTML."""
    if not floating_ips:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO FLOATING IPS ALLOCATED ]</div>'

    project_map = project_map or {}
    rows = ""
    for fip in floating_ips:
        status = fip.status.value if hasattr(fip.status, "value") else str(fip.status)
        status_class = get_status_class(status)
        project_id = getattr(fip, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('floating_ips', '{fip.id}', '{fip.floating_ip_address}')" title="Delete">Delete</button>
            </td>
            """

        # floating_port_id is the port on the external network holding the FIP
        floating_port_cell = "-"
        if fip.floating_port_id:
            floating_port_cell = f'<span class="uuid-value" data-full="{fip.floating_port_id}" onclick="copyUuid(this)">{fip.floating_port_id[:13]}...</span>'

        # port_id is the internal port the FIP is associated with
        internal_port_cell = "-"
        if fip.port_id:
            internal_port_cell = f'<span class="uuid-value" data-full="{fip.port_id}" onclick="copyUuid(this)">{fip.port_id[:13]}...</span>'

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{fip.id}" onclick="copyUuid(this)">{fip.id[:13]}...</span></td>
            <td>{fip.floating_ip_address}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{fip.fixed_ip_address or "-"}</td>
            <td class="uuid">{floating_port_cell}</td>
            <td class="uuid">{internal_port_cell}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Floating IP</th>
                <th>Status</th>
                <th>Fixed IP</th>
                <th>Floating Port</th>
                <th>Internal Port</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "floating-ips-table", len(floating_ips))


def render_security_groups_table(
    security_groups: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the security groups table HTML."""
    if not security_groups:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO SECURITY GROUPS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for sg in security_groups:
        rule_count = len(db.list_security_group_rules(security_group_id=sg.id))
        project_id = getattr(sg, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('security_groups', '{sg.id}', '{sg.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{sg.id}" onclick="copyUuid(this)">{sg.id[:13]}...</span></td>
            <td>{sg.name}</td>
            <td>{sg.description or "-"}</td>
            <td>{rule_count}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Description</th>
                <th>Rules</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "security-groups-table", len(security_groups))


def render_projects_table(projects: list, authenticated: bool) -> str:
    """Render the projects table HTML."""
    if not projects:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO PROJECTS FOUND ]</div>'

    rows = ""
    for project in projects:
        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('projects', '{project.id}', '{project.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{project.id}" onclick="copyUuid(this)">{project.id[:13]}...</span></td>
            <td>{project.name}</td>
            <td>{project.description or "-"}</td>
            <td>{"Yes" if project.enabled else "No"}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Description</th>
                <th>Enabled</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "projects-table", len(projects))


def render_users_table(users: list, authenticated: bool) -> str:
    """Render the users table HTML."""
    if not users:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO USERS FOUND ]</div>'

    rows = ""
    for user in users:
        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('users', '{user.id}', '{user.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{user.id}" onclick="copyUuid(this)">{user.id[:13]}...</span></td>
            <td>{user.name}</td>
            <td>{user.email or "-"}</td>
            <td>{"Yes" if user.enabled else "No"}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Email</th>
                <th>Enabled</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "users-table", len(users))


def render_flavors_table(flavors: list, authenticated: bool) -> str:
    """Render the flavors table HTML."""
    if not flavors:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO FLAVORS FOUND ]</div>'

    rows = ""
    for flavor in flavors:
        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('flavors', '{flavor.id}', '{flavor.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td>{flavor.id}</td>
            <td>{flavor.name}</td>
            <td>{flavor.vcpus}</td>
            <td>{flavor.ram} MB</td>
            <td>{flavor.disk} GB</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>VCPUs</th>
                <th>RAM</th>
                <th>Disk</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "flavors-table", len(flavors))


def render_keypairs_table(keypairs: list, authenticated: bool) -> str:
    """Render the keypairs table HTML."""
    if not keypairs:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO KEYPAIRS FOUND ]</div>'

    rows = ""
    for keypair in keypairs:
        fingerprint = keypair.fingerprint[:20] + "..." if keypair.fingerprint else "-"

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('keypairs', '{keypair.name}', '{keypair.name}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td>{keypair.name}</td>
            <td>{keypair.type}</td>
            <td class="uuid">{fingerprint}</td>
            <td>{keypair.created_at.strftime("%Y-%m-%d %H:%M:%S") if keypair.created_at else "-"}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Fingerprint</th>
                <th>Created</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "keypairs-table", len(keypairs))


def render_snapshots_table(
    snapshots: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the snapshots table HTML."""
    if not snapshots:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO SNAPSHOTS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for snapshot in snapshots:
        status = (
            snapshot.status.value if hasattr(snapshot.status, "value") else str(snapshot.status)
        )
        status_class = get_status_class(status)
        project_id = getattr(snapshot, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('snapshots', '{snapshot.id}', '{snapshot.name or snapshot.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{snapshot.id}" onclick="copyUuid(this)">{snapshot.id[:13]}...</span></td>
            <td>{snapshot.name or "-"}</td>
            <td><span class="status-badge {status_class}">{status}</span></td>
            <td>{snapshot.size} GB</td>
            <td class="uuid"><span class="uuid-value" data-full="{snapshot.volume_id}" onclick="copyUuid(this)">{snapshot.volume_id[:13]}...</span></td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>Size</th>
                <th>Volume ID</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "snapshots-table", len(snapshots))


def render_volume_types_table(volume_types: list, authenticated: bool) -> str:
    """Render the volume types table HTML."""
    if not volume_types:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO VOLUME TYPES FOUND ]</div>'

    rows = ""
    for vt in volume_types:
        public_badge = "Public" if vt.is_public else "Private"
        public_class = (
            "bg-green-100 text-green-800" if vt.is_public else "bg-yellow-100 text-yellow-800"
        )

        delete_btn = (
            f"""
                <button class="action-btn delete" onclick="deleteResource('volume_types', '{vt.id}', '{vt.name}')" title="Delete">Delete</button>
            """
            if authenticated
            else ""
        )

        rows += f"""
        <tr>
            <td style="max-width: 200px; overflow: hidden; text-overflow: ellipsis;">{vt.name}</td>
            <td style="max-width: 150px; overflow: hidden; text-overflow: ellipsis;" title="{vt.id}">{vt.id[:8]}...</td>
            <td><span class="px-2 py-1 text-xs rounded {public_class}">{public_badge}</span></td>
            <td style="max-width: 200px; overflow: hidden; text-overflow: ellipsis;">{vt.description or "—"}</td>
            <td class="text-sm text-[#6b7280]">{len(vt.extra_specs)} specs</td>
            <td>{delete_btn}</td>
        </tr>
        """

    table_html = f"""
    <table class="min-w-full">
        <thead class="border-b border-[#e5e7eb]">
            <tr class="text-left">
                <th class="px-4 py-2 font-semibold text-[#374151]">Name</th>
                <th class="px-4 py-2 font-semibold text-[#374151]">ID</th>
                <th class="px-4 py-2 font-semibold text-[#374151]">Visibility</th>
                <th class="px-4 py-2 font-semibold text-[#374151]">Description</th>
                <th class="px-4 py-2 font-semibold text-[#374151]">Extra Specs</th>
                {"<th class='px-4 py-2 font-semibold text-[#374151]'>Actions</th>" if authenticated else ""}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "volume-types-table", len(volume_types))


def esc(value: object) -> str:
    """HTML-escape a value for interpolation into a table cell.

    Used by the renderers added alongside the object storage, federation and
    OpenID Provider views. Names, claim keys and mapping rules are free-form
    operator input, and dropping them into the page unescaped lets a stray
    angle bracket break the markup.
    """
    return html.escape(str(value), quote=True)


def render_swift_containers_table(containers: list, usage_by_key: dict) -> str:
    """Render the object storage containers table HTML.

    Read-only: containers are created through the Swift API or a preset, and the
    dashboard's create/delete affordances stop at the resources it can safely
    round-trip.
    """
    if not containers:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO CONTAINERS FOUND ]</div>'

    rows = ""
    for container in containers:
        usage = usage_by_key.get((container.account, container.name), {})
        rows += f"""
        <tr>
            <td style="max-width: 260px; overflow: hidden; text-overflow: ellipsis;" title="{esc(container.account)}">{esc(container.account)}</td>
            <td>{esc(container.name)}</td>
            <td>{usage.get("object_count", 0)}</td>
            <td>{usage.get("bytes_used", 0)}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>Account</th>
                <th>Container</th>
                <th>Objects</th>
                <th>Bytes Used</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "swift-containers-table", len(containers))


def render_swift_accounts_table(accounts: list, usage_by_account: dict) -> str:
    """Render the object storage accounts table, including quotas."""
    if not accounts:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO OBJECT STORAGE ACCOUNTS FOUND ]</div>'

    rows = ""
    for account in accounts:
        usage = usage_by_account.get(account.name, {})
        quota_bytes = account.quota("quota-bytes")
        quota_count = account.quota("quota-count")
        rows += f"""
        <tr>
            <td style="max-width: 260px; overflow: hidden; text-overflow: ellipsis;" title="{esc(account.name)}">{esc(account.name)}</td>
            <td>{usage.get("container_count", 0)}</td>
            <td>{usage.get("object_count", 0)}</td>
            <td>{usage.get("bytes_used", 0)}</td>
            <td>{"unlimited" if quota_bytes < 0 else quota_bytes}</td>
            <td>{"unlimited" if quota_count < 0 else quota_count}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>Account</th>
                <th>Containers</th>
                <th>Objects</th>
                <th>Bytes Used</th>
                <th>Quota Bytes</th>
                <th>Quota Count</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "swift-accounts-table", len(accounts))


def render_identity_providers_table(providers: list, protocols_by_idp: dict) -> str:
    """Render the federation identity providers table HTML."""
    if not providers:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO IDENTITY PROVIDERS FOUND ]</div>'

    rows = ""
    for provider in providers:
        protocols = protocols_by_idp.get(provider.id, [])
        protocol_text = (
            ", ".join(f"{esc(p.id)} &rarr; {esc(p.mapping_id)}" for p in protocols) or "&mdash;"
        )
        remote_ids = (
            ", ".join(esc(r) for r in provider.remote_ids)
            if provider.remote_ids
            else "embedded only"
        )
        rows += f"""
        <tr>
            <td>{esc(provider.id)}</td>
            <td>{esc(provider.description) or "&mdash;"}</td>
            <td>{esc(provider.domain_id)}</td>
            <td>{"Yes" if provider.enabled else "No"}</td>
            <td style="max-width: 260px; overflow: hidden; text-overflow: ellipsis;" title="{protocol_text}">{protocol_text}</td>
            <td style="max-width: 240px; overflow: hidden; text-overflow: ellipsis;" title="{remote_ids}">{remote_ids}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Description</th>
                <th>Domain</th>
                <th>Enabled</th>
                <th>Protocols</th>
                <th>Trusted Issuers</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "identity-providers-table", len(providers))


def render_federation_mappings_table(mappings: list) -> str:
    """Render the federation attribute mappings table HTML."""
    if not mappings:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO MAPPINGS FOUND ]</div>'

    rows = ""
    for mapping in mappings:
        claims = sorted(
            {
                str(requirement.get("type", ""))
                for rule in mapping.rules
                for requirement in rule.get("remote", [])
                if requirement.get("type")
            }
        )
        user_types = sorted(
            {
                str(local["user"].get("type", "local"))
                for rule in mapping.rules
                for local in rule.get("local", [])
                if isinstance(local.get("user"), dict)
            }
        )
        rows += f"""
        <tr>
            <td>{esc(mapping.id)}</td>
            <td>{len(mapping.rules)}</td>
            <td>{", ".join(esc(c) for c in claims) or "&mdash;"}</td>
            <td>{", ".join(esc(t) for t in user_types) or "&mdash;"}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Rules</th>
                <th>Claims Matched</th>
                <th>User Type</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "federation-mappings-table", len(mappings))


def render_oidc_users_table(users: list) -> str:
    """Render the embedded OpenID Provider's end users table HTML."""
    if not users:
        return (
            '<div class="text-center py-8 text-[#4a5568]">[ NO OPENID PROVIDER USERS FOUND ]</div>'
        )

    rows = ""
    for user in users:
        groups = ", ".join(esc(g) for g in user.groups) if user.groups else "&mdash;"
        extra = ", ".join(esc(c) for c in sorted(user.claims)) if user.claims else "&mdash;"
        rows += f"""
        <tr>
            <td>{esc(user.username)}</td>
            <td>{esc(user.email) or "&mdash;"}</td>
            <td>{esc(user.name) or "&mdash;"}</td>
            <td style="max-width: 200px; overflow: hidden; text-overflow: ellipsis;" title="{groups}">{groups}</td>
            <td style="max-width: 220px; overflow: hidden; text-overflow: ellipsis;" title="{extra}">{extra}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>Username</th>
                <th>Email</th>
                <th>Name</th>
                <th>Groups</th>
                <th>Extra Claims</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "oidc-users-table", len(users))


def render_oidc_clients_table(clients: list) -> str:
    """Render the embedded OpenID Provider's relying parties table HTML."""
    if not clients:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO OPENID PROVIDER CLIENTS FOUND ]</div>'

    rows = ""
    for client in clients:
        redirects = (
            ", ".join(esc(u) for u in client.redirect_uris) if client.redirect_uris else "any"
        )
        rows += f"""
        <tr>
            <td>{esc(client.client_id)}</td>
            <td>{"confidential" if client.client_secret else "public"}</td>
            <td style="max-width: 300px; overflow: hidden; text-overflow: ellipsis;" title="{", ".join(esc(g) for g in client.grant_types)}">{", ".join(esc(g) for g in client.grant_types)}</td>
            <td style="max-width: 240px; overflow: hidden; text-overflow: ellipsis;" title="{redirects}">{redirects}</td>
        </tr>
        """

    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>Client ID</th>
                <th>Type</th>
                <th>Grant Types</th>
                <th>Redirect URIs</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "oidc-clients-table", len(clients))


def render_load_balancers_table(
    load_balancers: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the load balancers table HTML."""
    if not load_balancers:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO LOAD BALANCERS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for lb in load_balancers:
        prov_status = (
            lb.provisioning_status.value
            if hasattr(lb.provisioning_status, "value")
            else str(lb.provisioning_status)
        )
        op_status = (
            lb.operating_status.value
            if hasattr(lb.operating_status, "value")
            else str(lb.operating_status)
        )
        prov_class = get_status_class(prov_status)
        op_class = get_status_class(op_status)
        project_id = getattr(lb, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('loadbalancers', '{lb.id}', '{lb.name or lb.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{lb.id}" onclick="copyUuid(this)">{lb.id[:13]}...</span></td>
            <td>{lb.name or "-"}</td>
            <td>{lb.vip_address or "-"}</td>
            <td><span class="status-badge {prov_class}">{prov_status}</span></td>
            <td><span class="status-badge {op_class}">{op_status}</span></td>
            <td>{lb.provider}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>VIP Address</th>
                <th>Provisioning</th>
                <th>Operating</th>
                <th>Provider</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "load-balancers-table", len(load_balancers))


def render_listeners_table(
    listeners: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the listeners table HTML."""
    if not listeners:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO LISTENERS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for listener in listeners:
        prov_status = (
            listener.provisioning_status.value
            if hasattr(listener.provisioning_status, "value")
            else str(listener.provisioning_status)
        )
        prov_class = get_status_class(prov_status)
        protocol = (
            listener.protocol.value
            if hasattr(listener.protocol, "value")
            else str(listener.protocol)
        )
        project_id = getattr(listener, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('listeners', '{listener.id}', '{listener.name or listener.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{listener.id}" onclick="copyUuid(this)">{listener.id[:13]}...</span></td>
            <td>{listener.name or "-"}</td>
            <td>{protocol}</td>
            <td>{listener.protocol_port}</td>
            <td><span class="status-badge {prov_class}">{prov_status}</span></td>
            <td class="uuid"><span class="uuid-value" data-full="{listener.loadbalancer_id}" onclick="copyUuid(this)">{listener.loadbalancer_id[:13]}...</span></td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Protocol</th>
                <th>Port</th>
                <th>Status</th>
                <th>Load Balancer</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "listeners-table", len(listeners))


def render_pools_table(
    pools: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the pools table HTML."""
    if not pools:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO POOLS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for pool in pools:
        prov_status = (
            pool.provisioning_status.value
            if hasattr(pool.provisioning_status, "value")
            else str(pool.provisioning_status)
        )
        prov_class = get_status_class(prov_status)
        protocol = pool.protocol.value if hasattr(pool.protocol, "value") else str(pool.protocol)
        lb_algorithm = (
            pool.lb_algorithm.value
            if hasattr(pool.lb_algorithm, "value")
            else str(pool.lb_algorithm)
        )
        project_id = getattr(pool, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('pools', '{pool.id}', '{pool.name or pool.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{pool.id}" onclick="copyUuid(this)">{pool.id[:13]}...</span></td>
            <td>{pool.name or "-"}</td>
            <td>{protocol}</td>
            <td>{lb_algorithm}</td>
            <td><span class="status-badge {prov_class}">{prov_status}</span></td>
            <td>{len(pool.members)}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Protocol</th>
                <th>Algorithm</th>
                <th>Status</th>
                <th>Members</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "pools-table", len(pools))


def render_health_monitors_table(
    health_monitors: list, authenticated: bool, project_map: dict[str, str] | None = None
) -> str:
    """Render the health monitors table HTML."""
    if not health_monitors:
        return '<div class="text-center py-8 text-[#4a5568]">[ NO HEALTH MONITORS FOUND ]</div>'

    project_map = project_map or {}
    rows = ""
    for monitor in health_monitors:
        prov_status = (
            monitor.provisioning_status.value
            if hasattr(monitor.provisioning_status, "value")
            else str(monitor.provisioning_status)
        )
        prov_class = get_status_class(prov_status)
        mon_type = monitor.type.value if hasattr(monitor.type, "value") else str(monitor.type)
        project_id = getattr(monitor, "project_id", None) or ""
        project_cell = format_project_cell(project_id, project_map)

        actions = ""
        if authenticated:
            actions = f"""
            <td class="action-btns">
                <button class="action-btn delete" onclick="deleteResource('healthmonitors', '{monitor.id}', '{monitor.name or monitor.id[:8]}')" title="Delete">Delete</button>
            </td>
            """

        pool_id = monitor.pool_id or "-"
        pool_cell = (
            f'<span class="uuid-value" data-full="{pool_id}" onclick="copyUuid(this)">{pool_id[:13]}...</span>'
            if pool_id != "-"
            else "-"
        )

        rows += f"""
        <tr>
            <td class="uuid"><span class="uuid-value" data-full="{monitor.id}" onclick="copyUuid(this)">{monitor.id[:13]}...</span></td>
            <td>{monitor.name or "-"}</td>
            <td>{mon_type}</td>
            <td>{monitor.delay}s</td>
            <td>{monitor.timeout}s</td>
            <td><span class="status-badge {prov_class}">{prov_status}</span></td>
            <td class="uuid">{pool_cell}</td>
            <td>{project_cell}</td>
            {actions}
        </tr>
        """

    action_header = "<th>Actions</th>" if authenticated else ""
    table_html = f"""
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Type</th>
                <th>Delay</th>
                <th>Timeout</th>
                <th>Status</th>
                <th>Pool</th>
                <th>Project</th>
                {action_header}
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    """
    return wrap_table_with_pagination(table_html, "health-monitors-table", len(health_monitors))


def build_scenarios_content(
    all_scenarios: list,
    active_scenarios: list,
    stats: dict,
) -> str:
    """Build the scenarios tab content HTML."""
    active_ids = {s.id for s in active_scenarios}

    # Group scenarios by category
    categories: dict[str, list] = {}
    for scenario in all_scenarios:
        cat = scenario.category.value
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(scenario)

    # Build load slider
    load_slider = """
    <div class="load-slider-container">
        <h4>System Load Level</h4>
        <p style="font-size: 0.85rem; color: #8b949e; margin-bottom: 10px;">
            Drag the slider to inject artificial latency into all API responses
        </p>
        <input type="range" class="load-slider" min="0" max="100" value="0"
               oninput="setLoadLevel(this.value)">
        <div id="load-value" class="load-value">No delay</div>
    </div>
    """

    # Build preset buttons
    presets = """
    <div style="margin-bottom: 25px;">
        <h4 style="margin-bottom: 12px; color: #00d4ff;">Environment Presets</h4>
        <p style="font-size: 0.85rem; color: #6e7681; margin-bottom: 12px;">
            Apply pre-configured scenario combinations to simulate real-world conditions
        </p>
        <div style="display: flex; gap: 10px; flex-wrap: wrap;">
            <button class="btn btn-sm btn-success" onclick="applyPreset('healthy')" title="Reset all scenarios">
                Healthy
            </button>
            <button class="btn btn-sm" onclick="applyPreset('degraded')" title="Light load + slow database">
                Degraded
            </button>
            <button class="btn btn-sm" onclick="applyPreset('storage_crisis')" title="Storage issues + disk full">
                Storage Crisis
            </button>
            <button class="btn btn-sm" onclick="applyPreset('network_trouble')" title="Network partition + latency">
                Network Trouble
            </button>
            <button class="btn btn-sm btn-danger" onclick="applyPreset('overloaded')" title="Heavy load + MQ issues + slow DB">
                Overloaded
            </button>
            <button class="btn btn-sm btn-danger" onclick="applyPreset('meltdown')" title="Complete infrastructure failure">
                Meltdown
            </button>
        </div>
    </div>
    """

    # Build scenario cards by category
    scenario_sections = ""
    category_names = {
        "performance": "Performance / Load",
        "service_crash": "Service Crashes",
        "storage": "Storage Failures",
        "network": "Network Issues",
        "message_queue": "Message Queue",
        "database": "Database",
        "resource": "Resource Exhaustion",
        "authentication": "Authentication",
    }

    for cat, scenarios in sorted(categories.items()):
        cards = ""
        for scenario in scenarios:
            is_active = scenario.id in active_ids
            active_class = "active" if is_active else ""
            toggle_class = "active" if is_active else ""
            target = scenario.target_service or "all services"

            cards += f"""
            <div class="scenario-card {active_class}">
                <div class="scenario-info">
                    <h4>{scenario.name}</h4>
                    <p>{scenario.description}</p>
                    <p style="font-size: 0.75rem; color: #6e7681;">Target: {target}</p>
                </div>
                <div class="scenario-toggle {toggle_class}"
                     onclick="toggleScenario('{scenario.id}', {str(is_active).lower()})">
                </div>
            </div>
            """

        cat_name = category_names.get(cat, cat.replace("_", " ").title())
        scenario_sections += f"""
        <div class="scenario-category">
            <h4>{cat_name}</h4>
            {cards}
        </div>
        """

    # Build stats section
    global_stats = stats.get("global", {})
    stats_html = f"""
    <div style="margin-top: 30px;">
        <h4 style="color: #00d4ff; margin-bottom: 15px;">Injection Statistics</h4>
        <div class="scenario-stats">
            <div class="stat-card">
                <div class="stat-value">{len(active_scenarios)}</div>
                <div class="stat-label">Active Scenarios</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">{global_stats.get("times_triggered", 0)}</div>
                <div class="stat-label">Times Triggered</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">{global_stats.get("failures_injected", 0)}</div>
                <div class="stat-label">Failures Injected</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">{global_stats.get("total_delay_injected_ms", 0) // 1000}s</div>
                <div class="stat-label">Total Delay Added</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">{global_stats.get("timeouts_injected", 0)}</div>
                <div class="stat-label">Timeouts Injected</div>
            </div>
        </div>
    </div>
    """

    return f"""
    <div class="resource-group">
        <p style="margin-bottom: 20px; color: #8b949e;">
            Enable scenarios to simulate various failure conditions and test your integration's resilience.
            Active scenarios will inject delays, errors, or timeouts into API responses.
        </p>
        {load_slider}
        {presets}
        {scenario_sections}
        {stats_html}
    </div>
    """


def build_resource_presets_content(available_presets: list[dict]) -> str:
    """Build the resource presets section HTML."""
    # Build preset cards
    preset_cards = ""
    preset_descriptions = {
        "empty": "Minimal setup with only default resources",
        "development": "Small dev environment with project, network, and servers",
        "production": "Production-like with multiple projects, networks, and load balancers",
    }

    for preset in available_presets:
        name = preset.get("name", "unknown")
        description = preset.get("description", preset_descriptions.get(name, ""))
        file_name = preset.get("file", f"{name}.yaml")

        # Determine badge color based on preset type
        if name == "empty":
            badge_class = "bg-[#238636]"
            badge_text = "MINIMAL"
        elif name == "development":
            badge_class = "bg-[#1f6feb]"
            badge_text = "DEV"
        elif name == "production":
            badge_class = "bg-[#8957e5]"
            badge_text = "PROD"
        else:
            badge_class = "bg-[#6e7681]"
            badge_text = "CUSTOM"

        preset_cards += f"""
        <div class="preset-card" style="background: #161b22; border: 1px solid #30363d; padding: 16px; margin-bottom: 12px; display: flex; justify-content: space-between; align-items: center;">
            <div style="flex: 1;">
                <div style="display: flex; align-items: center; gap: 10px; margin-bottom: 8px;">
                    <h4 style="color: #c9d1d9; margin: 0; font-size: 1rem;">{name}</h4>
                    <span class="{badge_class}" style="color: white; padding: 2px 8px; font-size: 0.7rem; border-radius: 3px;">{badge_text}</span>
                </div>
                <p style="color: #8b949e; font-size: 0.85rem; margin: 0 0 6px 0;">{description}</p>
                <p style="color: #6e7681; font-size: 0.75rem; margin: 0;">File: {file_name}</p>
            </div>
            <div style="display: flex; gap: 8px;">
                <button class="btn btn-sm" onclick="previewResourcePreset('{name}')" title="Preview resources">
                    👁 Preview
                </button>
                <button class="btn btn-sm btn-primary" onclick="loadResourcePreset('{name}')" title="Load this preset">
                    ▶ Load
                </button>
            </div>
        </div>
        """

    if not preset_cards:
        preset_cards = """
        <div style="text-align: center; padding: 20px; color: #8b949e;">
            <p>No resource presets found.</p>
            <p style="font-size: 0.85rem;">Add YAML files to the presets directory to create presets.</p>
        </div>
        """

    return f"""
    <div class="resource-group">
        <p style="margin-bottom: 20px; color: #8b949e;">
            Load pre-configured resource sets to quickly set up OpenStack environments.
            Presets can create projects, networks, servers, volumes, and more.
        </p>

        <div style="margin-bottom: 20px;">
            <div style="background: #0d1117; border: 1px solid #f97316; border-left-width: 4px; padding: 12px 16px; margin-bottom: 16px;">
                <p style="color: #f97316; font-size: 0.85rem; margin: 0;">
                    <strong>Note:</strong> Loading a preset will create new resources. Existing resources with the same names will be skipped.
                </p>
            </div>
        </div>

        <h4 style="color: #00d4ff; margin-bottom: 16px;">Available Presets</h4>
        {preset_cards}
    </div>

    <!-- Preset Preview Modal -->
    <div id="preset-preview-modal" class="modal">
        <div class="modal-content preview-modal">
            <div class="modal-header">
                <h3>📦 <span id="preview-preset-name">Preset Name</span></h3>
                <button class="modal-close" onclick="closeModal('preset-preview-modal')">&times;</button>
            </div>

            <div class="preview-description" id="preview-description">
                Loading description...
            </div>

            <div class="preview-section">
                <div class="preview-section-title">
                    <span>Resources to Create</span>
                    <span style="color: #00ff41; font-weight: bold; margin-left: auto; padding-right: 12px;">Total: <span id="preview-total">0</span></span>
                </div>
                <div class="preview-grid" id="preview-stats">
                    <!-- Stats will be populated dynamically -->
                </div>
            </div>

            <div class="preview-actions">
                <button class="btn btn-primary" id="preview-load-btn" style="flex: 1;">
                    ▶ Load This Preset
                </button>
                <button class="btn btn-secondary" onclick="closeModal('preset-preview-modal')" style="flex: 1;">
                    Cancel
                </button>
            </div>
        </div>
    </div>
    """


def render_create_modals(
    flavors: list,
    images: list,
    networks: list,
    volumes: list,
    volume_types: list,
    subnets: list,
    load_balancers: list,
    listeners: list,
    pools: list,
    projects: list | None = None,
) -> str:
    """Render all create modals for resources."""
    projects = projects or []

    # Build flavor options
    flavor_options = "".join(
        [
            f'<option value="{f.id}">{f.name} ({f.vcpus} vCPU, {f.ram}MB RAM)</option>'
            for f in flavors
        ]
    )

    # Build image options
    image_options = '<option value="">No image (boot from volume)</option>'
    image_options += "".join([f'<option value="{i.id}">{i.name}</option>' for i in images])

    # Build network options
    network_options = '<option value="">Auto-select</option>'
    network_options += "".join([f'<option value="{n.id}">{n.name}</option>' for n in networks])

    # Build volume options
    volume_options = "".join(
        [f'<option value="{v.id}">{v.name or v.id[:8]} ({v.size}GB)</option>' for v in volumes]
    )

    # Build volume type options
    vol_type_options = '<option value="">Default</option>'
    vol_type_options += "".join(
        [f'<option value="{vt.name}">{vt.name}</option>' for vt in volume_types]
    )

    # Build external network options for floating IPs
    external_networks = [n for n in networks if n.external]
    ext_net_options = "".join(
        [f'<option value="{n.id}">{n.name}</option>' for n in external_networks]
    )

    # Build subnet options for load balancers
    subnet_options = '<option value="">Auto-select</option>'
    subnet_options += "".join(
        [f'<option value="{s.id}">{s.name or s.cidr} ({s.cidr})</option>' for s in subnets]
    )

    # Build load balancer options for listeners
    lb_options = "".join(
        [f'<option value="{lb.id}">{lb.name or lb.id[:8]}</option>' for lb in load_balancers]
    )

    # Build listener options for pools
    listener_options = '<option value="">None (standalone pool)</option>'
    listener_options += "".join(
        [
            f'<option value="{ls.id}">{ls.name or ls.id[:8]} (port {ls.protocol_port})</option>'
            for ls in listeners
        ]
    )

    # Build pool options for health monitors
    pool_options = "".join([f'<option value="{p.id}">{p.name or p.id[:8]}</option>' for p in pools])

    # Build project options for tenant-scoped resources
    project_options = '<option value="">Current project</option>'
    project_options += "".join([f'<option value="{p.id}">{p.name}</option>' for p in projects])

    return f"""
    <!-- Login Modal -->
    <div id="login-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Login to OpenStack Emulator</h3>
                <button class="modal-close" onclick="closeModal('login-modal')">&times;</button>
            </div>
            <div id="login-error" class="form-error" style="display: none;"></div>
            <form onsubmit="handleLogin(event)">
                <div class="form-group">
                    <label for="username">Username</label>
                    <input type="text" id="username" name="username" required placeholder="admin">
                </div>
                <div class="form-group">
                    <label for="password">Password</label>
                    <input type="password" id="password" name="password" required placeholder="s4l4dus">
                </div>
                <div class="form-group">
                    <label for="project_name">Project (optional)</label>
                    <input type="text" id="project_name" name="project_name" placeholder="admin">
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('login-modal')">Cancel</button>
                    <button type="submit" class="btn btn-success">Login</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Server Modal -->
    <div id="create-server-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Server</h3>
                <button class="modal-close" onclick="closeModal('create-server-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-server-form">
                <div class="form-group">
                    <label for="server-name">Name *</label>
                    <input type="text" id="server-name" name="name" required placeholder="my-server">
                </div>
                <div class="form-group">
                    <label for="server-flavor">Flavor *</label>
                    <select id="server-flavor" name="flavor_id" required>
                        {flavor_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="server-image">Image</label>
                    <select id="server-image" name="image_id">
                        {image_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="server-network">Network</label>
                    <select id="server-network" name="network_id">
                        {network_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="server-project">Project</label>
                    <select id="server-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-server-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('servers', 'create-server-form', 'create-server-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Volume Modal -->
    <div id="create-volume-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Volume</h3>
                <button class="modal-close" onclick="closeModal('create-volume-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-volume-form">
                <div class="form-group">
                    <label for="volume-name">Name *</label>
                    <input type="text" id="volume-name" name="name" required placeholder="my-volume">
                </div>
                <div class="form-group">
                    <label for="volume-size">Size (GB) *</label>
                    <input type="number" id="volume-size" name="size" required min="1" value="10">
                </div>
                <div class="form-group">
                    <label for="volume-description">Description</label>
                    <input type="text" id="volume-description" name="description" placeholder="Optional description">
                </div>
                <div class="form-group">
                    <label for="volume-type">Volume Type</label>
                    <select id="volume-type" name="volume_type">
                        {vol_type_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="volume-project">Project</label>
                    <select id="volume-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-volume-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('volumes', 'create-volume-form', 'create-volume-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Network Modal -->
    <div id="create-network-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Network</h3>
                <button class="modal-close" onclick="closeModal('create-network-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-network-form">
                <div class="form-group">
                    <label for="network-name">Name *</label>
                    <input type="text" id="network-name" name="name" required placeholder="my-network">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="shared">
                        Shared
                    </label>
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="external">
                        External Network
                    </label>
                </div>
                <div class="form-group">
                    <label for="network-project">Project</label>
                    <select id="network-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-network-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('networks', 'create-network-form', 'create-network-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Subnet Modal -->
    <div id="create-subnet-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Subnet</h3>
                <button class="modal-close" onclick="closeModal('create-subnet-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-subnet-form">
                <div class="form-group">
                    <label for="subnet-name">Name</label>
                    <input type="text" id="subnet-name" name="name" placeholder="my-subnet">
                </div>
                <div class="form-group">
                    <label for="subnet-network">Network *</label>
                    <select id="subnet-network" name="network_id" required>
                        {network_options.replace('<option value="">Auto-select</option>', "")}
                    </select>
                </div>
                <div class="form-group">
                    <label for="subnet-cidr">CIDR *</label>
                    <input type="text" id="subnet-cidr" name="cidr" required placeholder="192.168.1.0/24">
                </div>
                <div class="form-group">
                    <label for="subnet-gateway">Gateway IP</label>
                    <input type="text" id="subnet-gateway" name="gateway_ip" placeholder="192.168.1.1">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="enable_dhcp" checked>
                        Enable DHCP
                    </label>
                </div>
                <div class="form-group">
                    <label for="subnet-project">Project</label>
                    <select id="subnet-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-subnet-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('subnets', 'create-subnet-form', 'create-subnet-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Router Modal -->
    <div id="create-router-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Router</h3>
                <button class="modal-close" onclick="closeModal('create-router-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-router-form">
                <div class="form-group">
                    <label for="router-name">Name *</label>
                    <input type="text" id="router-name" name="name" required placeholder="my-router">
                </div>
                <div class="form-group">
                    <label for="router-ext-net">External Network</label>
                    <select id="router-ext-net" name="external_network_id">
                        <option value="">None</option>
                        {ext_net_options}
                    </select>
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label for="router-project">Project</label>
                    <select id="router-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-router-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('routers', 'create-router-form', 'create-router-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Floating IP Modal -->
    <div id="create-floating-ip-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Allocate Floating IP</h3>
                <button class="modal-close" onclick="closeModal('create-floating-ip-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-floating-ip-form">
                <div class="form-group">
                    <label for="fip-network">External Network *</label>
                    <select id="fip-network" name="floating_network_id" required>
                        {ext_net_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="fip-project">Project</label>
                    <select id="fip-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-floating-ip-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('floating_ips', 'create-floating-ip-form', 'create-floating-ip-modal')">Allocate</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Security Group Modal -->
    <div id="create-security-group-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Security Group</h3>
                <button class="modal-close" onclick="closeModal('create-security-group-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-security-group-form">
                <div class="form-group">
                    <label for="sg-name">Name *</label>
                    <input type="text" id="sg-name" name="name" required placeholder="my-security-group">
                </div>
                <div class="form-group">
                    <label for="sg-description">Description</label>
                    <input type="text" id="sg-description" name="description" placeholder="Security group description">
                </div>
                <div class="form-group">
                    <label for="sg-project">Project</label>
                    <select id="sg-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-security-group-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('security_groups', 'create-security-group-form', 'create-security-group-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Project Modal -->
    <div id="create-project-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Project</h3>
                <button class="modal-close" onclick="closeModal('create-project-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-project-form">
                <div class="form-group">
                    <label for="project-name">Name *</label>
                    <input type="text" id="project-name" name="name" required placeholder="my-project">
                </div>
                <div class="form-group">
                    <label for="project-description">Description</label>
                    <input type="text" id="project-description" name="description" placeholder="Project description">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="enabled" checked>
                        Enabled
                    </label>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-project-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('projects', 'create-project-form', 'create-project-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create User Modal -->
    <div id="create-user-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create User</h3>
                <button class="modal-close" onclick="closeModal('create-user-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-user-form">
                <div class="form-group">
                    <label for="user-name">Username *</label>
                    <input type="text" id="user-name" name="name" required placeholder="newuser">
                </div>
                <div class="form-group">
                    <label for="user-password">Password *</label>
                    <input type="password" id="user-password" name="password" required placeholder="password">
                </div>
                <div class="form-group">
                    <label for="user-email">Email</label>
                    <input type="email" id="user-email" name="email" placeholder="user@example.com">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="enabled" checked>
                        Enabled
                    </label>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-user-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('users', 'create-user-form', 'create-user-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Image Modal -->
    <div id="create-image-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Image</h3>
                <button class="modal-close" onclick="closeModal('create-image-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-image-form">
                <div class="form-group">
                    <label for="image-name">Name *</label>
                    <input type="text" id="image-name" name="name" required placeholder="my-image">
                </div>
                <div class="form-group">
                    <label for="image-disk-format">Disk Format</label>
                    <select id="image-disk-format" name="disk_format">
                        <option value="qcow2">qcow2</option>
                        <option value="raw">raw</option>
                        <option value="vmdk">vmdk</option>
                        <option value="vdi">vdi</option>
                        <option value="iso">iso</option>
                        <option value="ami">ami</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="image-container-format">Container Format</label>
                    <select id="image-container-format" name="container_format">
                        <option value="bare">bare</option>
                        <option value="ovf">ovf</option>
                        <option value="ova">ova</option>
                        <option value="aki">aki</option>
                        <option value="ari">ari</option>
                        <option value="ami">ami</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="image-visibility">Visibility</label>
                    <select id="image-visibility" name="visibility">
                        <option value="public">Public</option>
                        <option value="private">Private</option>
                        <option value="shared">Shared</option>
                        <option value="community">Community</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="image-project">Owner (Project)</label>
                    <select id="image-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-image-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('images', 'create-image-form', 'create-image-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Snapshot Modal -->
    <div id="create-snapshot-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Snapshot</h3>
                <button class="modal-close" onclick="closeModal('create-snapshot-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-snapshot-form">
                <div class="form-group">
                    <label for="snapshot-name">Name *</label>
                    <input type="text" id="snapshot-name" name="name" required placeholder="my-snapshot">
                </div>
                <div class="form-group">
                    <label for="snapshot-volume">Volume *</label>
                    <select id="snapshot-volume" name="volume_id" required>
                        {volume_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="snapshot-description">Description</label>
                    <input type="text" id="snapshot-description" name="description" placeholder="Snapshot description">
                </div>
                <div class="form-group">
                    <label for="snapshot-project">Project</label>
                    <select id="snapshot-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-snapshot-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('snapshots', 'create-snapshot-form', 'create-snapshot-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Volume Type Modal -->
    <div id="create-volume-type-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Volume Type</h3>
                <button class="modal-close" onclick="closeModal('create-volume-type-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-volume-type-form">
                <div class="form-group">
                    <label for="volume-type-name">Name *</label>
                    <input type="text" id="volume-type-name" name="name" required maxlength="255" placeholder="Enter volume type name">
                </div>
                <div class="form-group">
                    <label for="volume-type-description">Description</label>
                    <textarea id="volume-type-description" name="description" placeholder="Enter description (optional)" rows="3"></textarea>
                </div>
                <div class="form-group">
                    <label>
                        <input type="checkbox" id="volume-type-is-public" name="is_public" checked>
                        Public (visible to all projects)
                    </label>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-volume-type-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('volume_types', 'create-volume-type-form', 'create-volume-type-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Load Balancer Modal -->
    <div id="create-loadbalancer-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Load Balancer</h3>
                <button class="modal-close" onclick="closeModal('create-loadbalancer-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-loadbalancer-form">
                <div class="form-group">
                    <label for="lb-name">Name *</label>
                    <input type="text" id="lb-name" name="name" required placeholder="my-loadbalancer">
                </div>
                <div class="form-group">
                    <label for="lb-subnet">VIP Subnet</label>
                    <select id="lb-subnet" name="vip_subnet_id">
                        {subnet_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="lb-description">Description</label>
                    <input type="text" id="lb-description" name="description" placeholder="Load balancer description">
                </div>
                <div class="form-group">
                    <label for="lb-provider">Provider</label>
                    <select id="lb-provider" name="provider">
                        <option value="amphora">amphora</option>
                        <option value="ovn">ovn</option>
                    </select>
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label for="lb-project">Project</label>
                    <select id="lb-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-loadbalancer-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('loadbalancers', 'create-loadbalancer-form', 'create-loadbalancer-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Listener Modal -->
    <div id="create-listener-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Listener</h3>
                <button class="modal-close" onclick="closeModal('create-listener-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-listener-form">
                <div class="form-group">
                    <label for="listener-name">Name *</label>
                    <input type="text" id="listener-name" name="name" required placeholder="my-listener">
                </div>
                <div class="form-group">
                    <label for="listener-lb">Load Balancer *</label>
                    <select id="listener-lb" name="loadbalancer_id" required>
                        {lb_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="listener-protocol">Protocol</label>
                    <select id="listener-protocol" name="protocol">
                        <option value="HTTP">HTTP</option>
                        <option value="HTTPS">HTTPS</option>
                        <option value="TCP">TCP</option>
                        <option value="UDP">UDP</option>
                        <option value="TERMINATED_HTTPS">TERMINATED_HTTPS</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="listener-port">Protocol Port *</label>
                    <input type="number" id="listener-port" name="protocol_port" required min="1" max="65535" value="80">
                </div>
                <div class="form-group">
                    <label for="listener-description">Description</label>
                    <input type="text" id="listener-description" name="description" placeholder="Listener description">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label for="listener-project">Project</label>
                    <select id="listener-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-listener-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('listeners', 'create-listener-form', 'create-listener-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Pool Modal -->
    <div id="create-pool-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Pool</h3>
                <button class="modal-close" onclick="closeModal('create-pool-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-pool-form">
                <div class="form-group">
                    <label for="pool-name">Name *</label>
                    <input type="text" id="pool-name" name="name" required placeholder="my-pool">
                </div>
                <div class="form-group">
                    <label for="pool-listener">Listener</label>
                    <select id="pool-listener" name="listener_id">
                        {listener_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="pool-protocol">Protocol</label>
                    <select id="pool-protocol" name="protocol">
                        <option value="HTTP">HTTP</option>
                        <option value="HTTPS">HTTPS</option>
                        <option value="PROXY">PROXY</option>
                        <option value="TCP">TCP</option>
                        <option value="UDP">UDP</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="pool-algorithm">Load Balancing Algorithm</label>
                    <select id="pool-algorithm" name="lb_algorithm">
                        <option value="ROUND_ROBIN">Round Robin</option>
                        <option value="LEAST_CONNECTIONS">Least Connections</option>
                        <option value="SOURCE_IP">Source IP</option>
                        <option value="SOURCE_IP_PORT">Source IP Port</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="pool-description">Description</label>
                    <input type="text" id="pool-description" name="description" placeholder="Pool description">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label for="pool-project">Project</label>
                    <select id="pool-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-pool-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('pools', 'create-pool-form', 'create-pool-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Health Monitor Modal -->
    <div id="create-healthmonitor-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Health Monitor</h3>
                <button class="modal-close" onclick="closeModal('create-healthmonitor-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-healthmonitor-form">
                <div class="form-group">
                    <label for="hm-pool">Pool *</label>
                    <select id="hm-pool" name="pool_id" required>
                        {pool_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="hm-name">Name</label>
                    <input type="text" id="hm-name" name="name" placeholder="my-healthmonitor">
                </div>
                <div class="form-group">
                    <label for="hm-type">Type</label>
                    <select id="hm-type" name="type">
                        <option value="HTTP">HTTP</option>
                        <option value="HTTPS">HTTPS</option>
                        <option value="PING">PING</option>
                        <option value="TCP">TCP</option>
                        <option value="TLS-HELLO">TLS-HELLO</option>
                        <option value="UDP-CONNECT">UDP-CONNECT</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="hm-delay">Delay (seconds)</label>
                    <input type="number" id="hm-delay" name="delay" min="1" value="5">
                </div>
                <div class="form-group">
                    <label for="hm-timeout">Timeout (seconds)</label>
                    <input type="number" id="hm-timeout" name="timeout" min="1" value="5">
                </div>
                <div class="form-group">
                    <label for="hm-max-retries">Max Retries</label>
                    <input type="number" id="hm-max-retries" name="max_retries" min="1" max="10" value="3">
                </div>
                <div class="form-group">
                    <label for="hm-http-method">HTTP Method</label>
                    <select id="hm-http-method" name="http_method">
                        <option value="GET">GET</option>
                        <option value="HEAD">HEAD</option>
                        <option value="POST">POST</option>
                        <option value="PUT">PUT</option>
                        <option value="DELETE">DELETE</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="hm-url-path">URL Path</label>
                    <input type="text" id="hm-url-path" name="url_path" value="/" placeholder="/">
                </div>
                <div class="form-group">
                    <label for="hm-expected-codes">Expected Codes</label>
                    <input type="text" id="hm-expected-codes" name="expected_codes" value="200" placeholder="200">
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-group">
                    <label for="hm-project">Project</label>
                    <select id="hm-project" name="project_id">
                        {project_options}
                    </select>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-healthmonitor-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('healthmonitors', 'create-healthmonitor-form', 'create-healthmonitor-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>

    <!-- Create Pool Member Modal -->
    <div id="create-member-modal" class="modal">
        <div class="modal-content">
            <div class="modal-header">
                <h3>Create Pool Member</h3>
                <button class="modal-close" onclick="closeModal('create-member-modal')">&times;</button>
            </div>
            <div class="form-error" style="display: none;"></div>
            <form id="create-member-form">
                <div class="form-group">
                    <label for="member-pool">Pool *</label>
                    <select id="member-pool" name="pool_id" required>
                        {pool_options}
                    </select>
                </div>
                <div class="form-group">
                    <label for="member-name">Name</label>
                    <input type="text" id="member-name" name="name" placeholder="my-member">
                </div>
                <div class="form-group">
                    <label for="member-address">IP Address *</label>
                    <input type="text" id="member-address" name="address" required placeholder="192.168.1.10">
                </div>
                <div class="form-group">
                    <label for="member-port">Protocol Port *</label>
                    <input type="number" id="member-port" name="protocol_port" required min="1" max="65535" value="80">
                </div>
                <div class="form-group">
                    <label for="member-weight">Weight</label>
                    <input type="number" id="member-weight" name="weight" min="1" max="256" value="1">
                </div>
                <div class="form-group">
                    <label for="member-subnet">Subnet</label>
                    <select id="member-subnet" name="subnet_id">
                        {subnet_options}
                    </select>
                </div>
                <div class="form-group">
                    <label class="checkbox-label">
                        <input type="checkbox" name="admin_state_up" checked>
                        Admin State Up
                    </label>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn btn-secondary" onclick="closeModal('create-member-modal')">Cancel</button>
                    <button type="button" class="btn btn-success" onclick="createResource('members', 'create-member-form', 'create-member-modal')">Create</button>
                </div>
            </form>
        </div>
    </div>
    """


@router.get("/", response_class=HTMLResponse)
async def status_page(
    request: Request,
    auth_token: str | None = Cookie(default=None),
) -> str:
    """Render the main status page."""
    # Determine the host from the request
    host = request.headers.get("host", "localhost:10000").split(":")[0]
    if host == "localhost" or host == "127.0.0.1":
        check_host = "localhost"
    else:
        check_host = host

    # Check authentication
    current_user = get_current_user(auth_token)
    authenticated = current_user is not None

    # Check service health
    service_status = {}
    for service, info in SERVICES.items():
        port = info["port"] + db.port_offset
        is_healthy = await check_service_health(check_host, port)
        service_status[service] = {
            "name": info["name"],
            "port": port,
            "healthy": is_healthy,
        }

    # Build service cards HTML
    # Map services to resource tabs
    service_to_tab = {
        "keystone": "identity",
        "nova": "compute",
        "cinder": "storage",
        "glance": "storage",
        "neutron": "network",
        "octavia": "loadbalancer",
        "placement": "compute",
        "swift": "storage",
        "oidc": "identity",
    }
    # Services whose card opens a page rather than a tab.
    service_to_page = {"scenarios": "/scenarios"}
    service_cards = ""
    for service, status in service_status.items():
        if status["healthy"]:
            glow_class = "box-glow-green"
            border_color = "border-[#00ff41]"
            status_color = "text-[#00ff41]"
            status_text = "ONLINE"
            indicator = "animate-pulse"
        else:
            glow_class = "box-glow-red"
            border_color = "border-[#ff3366]"
            status_color = "text-[#ff3366]"
            status_text = "OFFLINE"
            indicator = ""
        target_tab = service_to_tab.get(service)
        target_page = service_to_page.get(service)
        base_class = f"bg-[#0d1117] border {border_color} p-5 {glow_class} relative"
        if target_tab:
            link_attrs = (
                f'class="{base_class} service-card-link" '
                f"onclick=\"switchTab('{target_tab}')\" "
                f'title="Click to view {target_tab} resources"'
            )
        elif target_page:
            link_attrs = (
                f'class="{base_class} service-card-link" '
                f"onclick=\"window.location.href='{target_page}'\" "
                f'title="Open {target_page}"'
            )
        else:
            # No resource view for this service; a card that silently jumped to
            # an unrelated tab was worse than one that does nothing.
            link_attrs = f'class="{base_class}"'
        service_cards += f"""
        <div {link_attrs}>
            <div class="absolute top-2 right-2 w-2 h-2 rounded-full bg-current {status_color} {indicator}"></div>
            <div class="text-[#00d4ff] text-xs uppercase tracking-wider mb-1">{status["name"]}</div>
            <div class="text-lg font-semibold text-[#e2e8f0] mb-3">{service.upper()}</div>
            <div class="text-xs text-[#4a5568] space-y-1">
                <div>PORT: <span class="text-[#ffb000]">{status["port"]}</span></div>
                <div>STATUS: <span class="{status_color}">{status_text}</span></div>
            </div>
        </div>
        """

    # Get resource counts
    servers = db.list_servers()
    volumes = db.list_volumes()
    images = db.list_glance_images()
    networks = db.list_networks()
    subnets = db.list_subnets()
    ports = db.list_ports()
    routers = db.list_routers()
    floating_ips = db.list_floating_ips()
    security_groups = db.list_security_groups()
    projects = db.list_projects()
    users = db.list_users()
    flavors = db.list_flavors()
    keypairs = list(db._keypairs.values())
    snapshots = db.list_snapshots()
    volume_types = db.list_volume_types()
    # Swift resources
    swift_accounts = db.list_swift_accounts()
    swift_containers = db.list_swift_containers()
    swift_account_usage = {a.name: db.get_swift_account_usage(a.name) for a in swift_accounts}
    swift_container_usage = {
        (c.account, c.name): db.get_swift_container_usage(c.account, c.name)
        for c in swift_containers
    }
    # Federation and the embedded OpenID Provider
    identity_providers = db.list_identity_providers()
    federation_protocols = db.list_all_federation_protocols()
    protocols_by_idp: dict[str, list] = {}
    for protocol in federation_protocols:
        protocols_by_idp.setdefault(protocol.identity_provider_id, []).append(protocol)
    federation_mappings = db.list_federation_mappings()
    oidc_clients = db.list_oidc_clients()
    oidc_users = db.list_oidc_users()
    # Octavia resources
    load_balancers = db.list_load_balancers()
    listeners = db.list_listeners()
    pools = db.list_pools()
    health_monitors = db.list_health_monitors()

    # Build project lookup map for displaying project names in tables
    project_map = {p.id: p.name for p in projects}

    # Build authentication section
    if authenticated and current_user:
        auth_section = f"""
        <div class="flex items-center gap-4">
            <div class="flex items-center gap-3">
                <div class="w-9 h-9 bg-[#00ff41] bg-opacity-20 border border-[#00ff41] flex items-center justify-center text-[#00ff41] font-bold text-sm">{current_user["name"][0].upper()}</div>
                <div>
                    <div class="text-[#00ff41] text-sm">{current_user["name"]}</div>
                    <div class="text-[#4a5568] text-xs">{current_user["project_name"] or "No project"}</div>
                </div>
            </div>
            <button class="btn btn-danger btn-sm" onclick="handleLogout()">LOGOUT</button>
        </div>
        """
    else:
        auth_section = """
        <div class="flex items-center">
            <button class="btn btn-success" onclick="openModal('login-modal')">LOGIN</button>
        </div>
        """

    # Build readonly notice for unauthenticated users
    readonly_notice = ""
    if not authenticated:
        readonly_notice = """
        <div class="bg-[#ffb000] bg-opacity-10 border border-[#ffb000] text-[#ffb000] px-5 py-3 mb-6 flex items-center gap-3 text-sm">
            <span class="text-lg">!</span>
            <span>READ-ONLY MODE // <a href="#" onclick="openModal('login-modal'); return false;" class="underline hover:text-white">AUTHENTICATE</a> to access system controls</span>
        </div>
        """

    # Build create buttons (only shown when authenticated)
    def create_btn(modal_id: str, label: str) -> str:
        if authenticated:
            return f'<button class="btn btn-sm btn-success" onclick="openModal(\'{modal_id}\')">{label}</button>'
        return ""

    # Build modals
    modals = render_create_modals(
        flavors,
        images,
        networks,
        volumes,
        volume_types,
        subnets,
        load_balancers,
        listeners,
        pools,
        projects,
    )

    # Get active scenario count for badge display in header
    active_scenarios = scenario_manager.get_active_scenarios()
    active_count = len(active_scenarios)
    scenarios_badge = (
        f'<span class="count-badge" style="background: #f97316;">{active_count}</span>'
        if active_count > 0
        else ""
    )

    # Build the full HTML page
    html = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>OPENSTACK EMULATOR // SYSTEM STATUS</title>
        {CSS_STYLES}
    </head>
    <body class="min-h-screen">
        <div id="toast-container" class="toast-container"></div>

        <!-- Header -->
        <header class="bg-[#0d1117] border-b border-[#1e3a5f] py-6 mb-8">
            <div class="max-w-7xl mx-auto px-6">
                <div class="flex justify-between items-center">
                    <div>
                        <div class="text-[#4a5568] text-xs uppercase tracking-widest mb-1">// SYSTEM INTERFACE v1.0</div>
                        <h1 class="text-2xl font-bold text-[#00ff41] glow-green tracking-wide">OPENSTACK EMULATOR</h1>
                        <p class="text-[#00d4ff] text-sm mt-1">Real-time monitoring &amp; resource management</p>
                    </div>
                    <div class="flex items-center gap-4">
                        <a href="/scenarios" class="btn" style="background: linear-gradient(135deg, #f97316 0%, #ea580c 100%); border-color: #f97316;">
                            <span class="mr-2">⚡</span> SCENARIOS {scenarios_badge}
                        </a>
                        <a href="/notifications" class="btn">
                            <span class="mr-2">✉</span> NOTIFICATIONS
                        </a>
                        <a href="/presets" class="btn" style="background: linear-gradient(135deg, #8957e5 0%, #7c3aed 100%); border-color: #8957e5;">
                            <span class="mr-2">📦</span> PRESETS
                        </a>
                        <button class="btn btn-primary" onclick="location.reload()">
                            <span class="mr-2">↻</span> REFRESH
                        </button>
                        {auth_section}
                    </div>
                </div>
            </div>
        </header>

        <div class="max-w-7xl mx-auto px-6 pb-12">
            {readonly_notice}

            <!-- Service Status Cards -->
            <div class="mb-8">
                <div class="flex items-center gap-3 mb-4">
                    <span class="text-[#00d4ff] text-lg">■</span>
                    <h2 class="text-lg font-semibold text-[#00d4ff] uppercase tracking-wider">Service Status</h2>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#1e3a5f] to-transparent"></div>
                </div>
                <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4">
                    {service_cards}
                </div>
            </div>

            <!-- Tabbed Resources -->
            <div class="bg-[#0d1117] border border-[#1e3a5f] p-6">
                <div class="flex items-center gap-3 mb-6">
                    <span class="text-[#00ff41] text-lg">■</span>
                    <h2 class="text-lg font-semibold text-[#00ff41] uppercase tracking-wider">Resources</h2>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#1e3a5f] to-transparent"></div>
                </div>

                <div class="tabs">
                    <button class="tab active" data-tab="compute" onclick="switchTab('compute')">[ COMPUTE ]</button>
                    <button class="tab" data-tab="storage" onclick="switchTab('storage')">[ STORAGE ]</button>
                    <button class="tab" data-tab="network" onclick="switchTab('network')">[ NETWORK ]</button>
                    <button class="tab" data-tab="loadbalancer" onclick="switchTab('loadbalancer')">[ LOAD BALANCER ]</button>
                    <button class="tab" data-tab="identity" onclick="switchTab('identity')">[ IDENTITY ]</button>
                </div>

                <!-- Compute Tab -->
                <div id="tab-compute" class="tab-content active">
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Servers
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(servers)}</span>
                            </h3>
                            {create_btn("create-server-modal", "+ NEW")}
                        </div>
                        {render_servers_table(servers, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Flavors
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(flavors)}</span>
                            </h3>
                        </div>
                        {render_flavors_table(flavors, authenticated)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Keypairs
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(keypairs)}</span>
                            </h3>
                        </div>
                        {render_keypairs_table(keypairs, authenticated)}
                    </div>
                </div>

                <!-- Storage Tab -->
                <div id="tab-storage" class="tab-content">
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Images
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(images)}</span>
                            </h3>
                            {create_btn("create-image-modal", "+ NEW")}
                        </div>
                        {render_images_table(images, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Volumes
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(volumes)}</span>
                            </h3>
                            {create_btn("create-volume-modal", "+ NEW")}
                        </div>
                        {render_volumes_table(volumes, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Snapshots
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(snapshots)}</span>
                            </h3>
                            {create_btn("create-snapshot-modal", "+ NEW")}
                        </div>
                        {render_snapshots_table(snapshots, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Volume Types
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(volume_types)}</span>
                            </h3>
                            {create_btn("create-volume-type-modal", "+ NEW")}
                        </div>
                        {render_volume_types_table(volume_types, authenticated)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Object Storage Accounts
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(swift_accounts)}</span>
                            </h3>
                        </div>
                        {render_swift_accounts_table(swift_accounts, swift_account_usage)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Object Storage Containers
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(swift_containers)}</span>
                            </h3>
                        </div>
                        {render_swift_containers_table(swift_containers, swift_container_usage)}
                    </div>
                </div>

                <!-- Network Tab -->
                <div id="tab-network" class="tab-content">
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Networks
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(networks)}</span>
                            </h3>
                            {create_btn("create-network-modal", "+ NEW")}
                        </div>
                        {render_networks_table(networks, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Subnets
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(subnets)}</span>
                            </h3>
                            {create_btn("create-subnet-modal", "+ NEW")}
                        </div>
                        {render_subnets_table(subnets, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Ports
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(ports)}</span>
                            </h3>
                        </div>
                        {render_ports_table(ports, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Routers
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(routers)}</span>
                            </h3>
                            {create_btn("create-router-modal", "+ NEW")}
                        </div>
                        {render_routers_table(routers, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Floating IPs
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(floating_ips)}</span>
                            </h3>
                            {create_btn("create-floating-ip-modal", "+ ALLOCATE")}
                        </div>
                        {render_floating_ips_table(floating_ips, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Security Groups
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(security_groups)}</span>
                            </h3>
                            {create_btn("create-security-group-modal", "+ NEW")}
                        </div>
                        {render_security_groups_table(security_groups, authenticated, project_map)}
                    </div>
                </div>

                <!-- Load Balancer Tab -->
                <div id="tab-loadbalancer" class="tab-content">
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Load Balancers
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(load_balancers)}</span>
                            </h3>
                            {create_btn("create-loadbalancer-modal", "+ NEW")}
                        </div>
                        {render_load_balancers_table(load_balancers, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Listeners
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(listeners)}</span>
                            </h3>
                            {create_btn("create-listener-modal", "+ NEW")}
                        </div>
                        {render_listeners_table(listeners, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Pools
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(pools)}</span>
                            </h3>
                            {create_btn("create-pool-modal", "+ NEW")}
                        </div>
                        {render_pools_table(pools, authenticated, project_map)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Health Monitors
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(health_monitors)}</span>
                            </h3>
                            {create_btn("create-healthmonitor-modal", "+ NEW")}
                        </div>
                        {render_health_monitors_table(health_monitors, authenticated, project_map)}
                    </div>
                </div>

                <!-- Identity Tab -->
                <div id="tab-identity" class="tab-content">
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Projects
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(projects)}</span>
                            </h3>
                            {create_btn("create-project-modal", "+ NEW")}
                        </div>
                        {render_projects_table(projects, authenticated)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Users
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(users)}</span>
                            </h3>
                            {create_btn("create-user-modal", "+ NEW")}
                        </div>
                        {render_users_table(users, authenticated)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Identity Providers
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(identity_providers)}</span>
                            </h3>
                        </div>
                        {render_identity_providers_table(identity_providers, protocols_by_idp)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> Attribute Mappings
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(federation_mappings)}</span>
                            </h3>
                        </div>
                        {render_federation_mappings_table(federation_mappings)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> OpenID Provider Clients
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(oidc_clients)}</span>
                            </h3>
                        </div>
                        {render_oidc_clients_table(oidc_clients)}
                    </div>
                    <div class="mb-8">
                        <div class="flex justify-between items-center mb-4">
                            <h3 class="text-[#00d4ff] uppercase tracking-wider flex items-center gap-2">
                                <span class="text-[#ffb000]">&gt;</span> OpenID Provider Users
                                <span class="bg-[#00d4ff] bg-opacity-20 text-[#00d4ff] px-2 py-0.5 text-xs border border-[#00d4ff]">{len(oidc_users)}</span>
                            </h3>
                        </div>
                        {render_oidc_users_table(oidc_users)}
                    </div>
                </div>
            </div>

            <!-- Footer -->
            <div class="mt-8 text-center text-[#4a5568] text-xs">
                <div class="mb-2">═══════════════════════════════════════════════════════════════</div>
                <div>OPENSTACK EMULATOR // DEVELOPMENT &amp; TESTING ENVIRONMENT</div>
                <div class="text-[#00d4ff] mt-2">From the team that builds <a href="https://waldur.com" target="_blank" class="underline hover:text-[#00ff41] transition-colors">Waldur</a></div>
                <div class="text-[#1e3a5f] mt-1">Auto-refresh in 30 seconds</div>
            </div>
        </div>

        {modals}
        {JS_SCRIPT}
    </body>
    </html>
    """

    return html


@router.get("/scenarios", response_class=HTMLResponse)
async def scenarios_page(
    request: Request,
    auth_token: str | None = Cookie(default=None),
) -> str:
    """Render the dedicated scenarios management page."""
    # Get scenarios data
    all_scenarios = scenario_manager.list_scenarios()
    active_scenarios = scenario_manager.get_active_scenarios()
    stats = scenario_manager.get_stats()
    active_count = len(active_scenarios)

    # Build scenarios content HTML
    scenarios_content = build_scenarios_content(all_scenarios, active_scenarios, stats)

    # Build the full HTML page
    html = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>OPENSTACK EMULATOR // SCENARIOS</title>
        {CSS_STYLES}
    </head>
    <body class="min-h-screen">
        <div id="toast-container" class="toast-container"></div>

        <!-- Header -->
        <header class="bg-[#0d1117] border-b border-[#1e3a5f] py-6 mb-8">
            <div class="max-w-7xl mx-auto px-6">
                <div class="flex justify-between items-center">
                    <div>
                        <div class="text-[#4a5568] text-xs uppercase tracking-widest mb-1">// FAILURE INJECTION SYSTEM</div>
                        <h1 class="text-2xl font-bold text-[#f97316] tracking-wide">SCENARIO MANAGER</h1>
                        <p class="text-[#00d4ff] text-sm mt-1">Simulate failures, latency, and chaos conditions</p>
                    </div>
                    <div class="flex items-center gap-4">
                        <a href="/" class="btn btn-primary">
                            <span class="mr-2">←</span> BACK TO STATUS
                        </a>
                        <a href="/presets" class="btn" style="background: linear-gradient(135deg, #8957e5 0%, #7c3aed 100%); border-color: #8957e5;">
                            <span class="mr-2">📦</span> PRESETS
                        </a>
                        <button class="btn btn-secondary" onclick="location.reload()">
                            <span class="mr-2">↻</span> REFRESH
                        </button>
                    </div>
                </div>
            </div>
        </header>

        <div class="max-w-7xl mx-auto px-6 pb-12">
            <!-- Active Scenarios Summary -->
            <div class="mb-8 bg-[#0d1117] border border-[#1e3a5f] p-6">
                <div class="flex items-center gap-3 mb-4">
                    <span class="text-[#f97316] text-lg">⚡</span>
                    <h2 class="text-lg font-semibold text-[#f97316] uppercase tracking-wider">Active Scenarios</h2>
                    <span class="bg-[#f97316] bg-opacity-20 text-[#f97316] px-3 py-1 text-sm border border-[#f97316]">{active_count} ACTIVE</span>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#f97316] to-transparent"></div>
                </div>
                <p class="text-[#4a5568] text-sm mb-4">
                    Enable scenarios below to inject failures and latency into API responses.
                    Use this to test how your applications handle degraded OpenStack conditions.
                </p>
            </div>

            <!-- Scenarios Content -->
            <div class="bg-[#0d1117] border border-[#1e3a5f] p-6 mb-8">
                <div class="flex items-center gap-3 mb-6">
                    <span class="text-[#00ff41] text-lg">■</span>
                    <h2 class="text-lg font-semibold text-[#00ff41] uppercase tracking-wider">Scenario Configuration</h2>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#1e3a5f] to-transparent"></div>
                </div>
                {scenarios_content}
            </div>

            <!-- Footer -->
            <div class="mt-8 text-center text-[#4a5568] text-xs">
                <div class="mb-2">═══════════════════════════════════════════════════════════════</div>
                <div>OPENSTACK EMULATOR // SCENARIO INJECTION SYSTEM</div>
                <div class="text-[#00d4ff] mt-2">From the team that builds <a href="https://waldur.com" target="_blank" class="underline hover:text-[#00ff41] transition-colors">Waldur</a></div>
                <div class="text-[#1e3a5f] mt-1">Changes take effect immediately</div>
            </div>
        </div>

        {JS_SCRIPT}
    </body>
    </html>
    """

    return html


# Reads the log every two seconds. Everything from the log reaches the page
# through textContent: names in it were chosen by API clients.
NOTIFICATIONS_SCRIPT = """
<script>
    const COLORS = {published: '#00ff41', queued: '#ffb000', lost: '#ff4444', no_broker: '#8b949e'};
    const LIMIT = 100;

    function subject(payload) {
        const body = payload.port || payload.network || payload.subnet || payload;
        return body.display_name || body.name || body.instance_id || body.volume_id || body.id || '';
    }

    function detail(payload) {
        const body = payload.port || payload.network || payload.subnet || payload;
        return body.state || body.device_owner || body.status || '';
    }

    function addRow(record) {
        const row = document.createElement('tr');
        const status = record.status + (record.copies > 1 ? ' x' + record.copies : '');
        const cells = [
            record.message.timestamp.slice(11, 19), record.service, record.event_type,
            subject(record.message.payload), detail(record.message.payload),
            status, record.scenarios.join(', '),
        ];
        for (const text of cells) {
            row.insertCell().textContent = text;
        }
        row.cells[5].style.color = COLORS[record.status] || '';
        row.title = JSON.stringify(record.message.payload, null, 2);
        return row;
    }

    async function refresh() {
        try {
            const response = await fetch('/api/notifications?limit=' + LIMIT);
            const data = await response.json();
            const rows = data.notifications.reverse().map(addRow);
            document.getElementById('notification-rows').replaceChildren(...rows);
            document.getElementById('notification-empty').hidden = rows.length > 0;
            const status = data.status;
            document.getElementById('notification-status').textContent = !status.enabled
                ? 'No broker configured: notifications are logged here but sent nowhere.'
                : (status.connected ? 'Connected to ' : 'Not connected to ') + status.broker
                    + ', queue ' + status.topics.map(t => t + '.info').join(', ')
                    + ', ' + status.pending + ' waiting'
                    + (status.last_error ? '. Last error: ' + status.last_error : '');
        } catch (error) {
            document.getElementById('notification-status').textContent = 'Emulator unreachable';
        }
    }

    refresh();
    setInterval(refresh, 2000);
</script>
"""


@router.get("/notifications", response_class=HTMLResponse)
async def notifications_page() -> str:
    """Render the live log of notifications sent to the message bus."""
    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>OPENSTACK EMULATOR // NOTIFICATIONS</title>
        {CSS_STYLES}
        <style>
            /* Keep every column in view when the window shares the screen */
            @media (max-width: 1100px) {{
                th, td {{ padding: 8px 6px !important; font-size: 12px; }}
                td:nth-child(3), td:nth-child(4), td:nth-child(7) {{ overflow-wrap: anywhere; }}
                th {{ letter-spacing: 0 !important; }}
            }}
        </style>
    </head>
    <body class="min-h-screen">
        <header class="bg-[#0d1117] border-b border-[#1e3a5f] py-6 mb-8">
            <div class="max-w-7xl mx-auto px-6 flex flex-wrap gap-4 justify-between items-center">
                <div>
                    <div class="text-[#4a5568] text-xs uppercase tracking-widest mb-1">// MESSAGE BUS</div>
                    <h1 class="text-2xl font-bold text-[#00ff41] tracking-wide">NOTIFICATIONS</h1>
                    <p class="text-[#00d4ff] text-sm mt-1" id="notification-status">Loading</p>
                </div>
                <div class="flex items-center gap-4">
                    <a href="/" class="btn btn-primary"><span class="mr-2">←</span> BACK TO STATUS</a>
                    <a href="/scenarios" class="btn"><span class="mr-2">⚡</span> SCENARIOS</a>
                </div>
            </div>
        </header>
        <div class="max-w-7xl mx-auto px-6 pb-12">
            <p class="text-[#4a5568] text-sm mb-4">
                What Nova, Cinder and Neutron announced, newest first. Hover over a row for its payload.
                The Message Queue scenarios lose, delay, repeat or corrupt notifications.
            </p>
            <table>
                <thead>
                    <tr><th>Time (UTC)</th><th>Service</th><th>Event</th><th>Object</th><th>State</th>
                        <th>Delivery</th><th>Scenarios</th></tr>
                </thead>
                <tbody id="notification-rows"></tbody>
            </table>
            <p id="notification-empty" class="text-[#4a5568] text-sm mt-4">
                Nothing yet. Create a server or a volume, and it appears here.
            </p>
        </div>
        {NOTIFICATIONS_SCRIPT}
    </body>
    </html>
    """


@router.get("/api/notifications")
async def api_notifications(limit: int = Query(default=100, ge=1, le=1000)) -> dict:
    """The recent notifications and the delivery state, for the notifications page."""
    return {
        "notifications": [r.to_dict() for r in db.notifications.records(limit=limit)],
        "status": db.notifications.status(),
    }


@router.get("/presets", response_class=HTMLResponse)
async def presets_page(
    request: Request,
    auth_token: str | None = Cookie(default=None),
) -> str:
    """Render the dedicated resource presets management page."""
    # Get resource presets
    preset_loader = PresetLoader(db)
    available_presets = preset_loader.list_available_presets()
    resource_presets_content = build_resource_presets_content(available_presets)
    preset_count = len(available_presets)

    # Build the full HTML page
    html = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>OPENSTACK EMULATOR // RESOURCE PRESETS</title>
        {CSS_STYLES}
    </head>
    <body class="min-h-screen">
        <div id="toast-container" class="toast-container"></div>

        <!-- Header -->
        <header class="bg-[#0d1117] border-b border-[#1e3a5f] py-6 mb-8">
            <div class="max-w-7xl mx-auto px-6">
                <div class="flex justify-between items-center">
                    <div>
                        <div class="text-[#4a5568] text-xs uppercase tracking-widest mb-1">// RESOURCE MANAGEMENT SYSTEM</div>
                        <h1 class="text-2xl font-bold text-[#8957e5] tracking-wide">RESOURCE PRESETS</h1>
                        <p class="text-[#00d4ff] text-sm mt-1">Load pre-configured OpenStack environments</p>
                    </div>
                    <div class="flex items-center gap-4">
                        <a href="/" class="btn btn-primary">
                            <span class="mr-2">←</span> BACK TO STATUS
                        </a>
                        <a href="/scenarios" class="btn" style="background: linear-gradient(135deg, #f97316 0%, #ea580c 100%); border-color: #f97316;">
                            <span class="mr-2">⚡</span> SCENARIOS
                        </a>
                        <button class="btn btn-secondary" onclick="location.reload()">
                            <span class="mr-2">↻</span> REFRESH
                        </button>
                    </div>
                </div>
            </div>
        </header>

        <div class="max-w-7xl mx-auto px-6 pb-12">
            <!-- Presets Overview -->
            <div class="mb-8 bg-[#0d1117] border border-[#1e3a5f] p-6">
                <div class="flex items-center gap-3 mb-4">
                    <span class="text-[#8957e5] text-lg">📦</span>
                    <h2 class="text-lg font-semibold text-[#8957e5] uppercase tracking-wider">Available Presets</h2>
                    <span class="bg-[#8957e5] bg-opacity-20 text-[#8957e5] px-3 py-1 text-sm border border-[#8957e5]">{preset_count} PRESETS</span>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#8957e5] to-transparent"></div>
                </div>
                <p class="text-[#4a5568] text-sm mb-4">
                    Load pre-configured resource presets to quickly set up your OpenStack environment.
                    Presets include projects, networks, servers, volumes, and more.
                </p>
            </div>

            <!-- Presets Content -->
            <div class="bg-[#0d1117] border border-[#1e3a5f] p-6 mb-8">
                <div class="flex items-center gap-3 mb-6">
                    <span class="text-[#00ff41] text-lg">■</span>
                    <h2 class="text-lg font-semibold text-[#00ff41] uppercase tracking-wider">Preset Configuration</h2>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#1e3a5f] to-transparent"></div>
                </div>
                {resource_presets_content}
            </div>

            <!-- Usage Info -->
            <div class="bg-[#0d1117] border border-[#1e3a5f] p-6">
                <div class="flex items-center gap-3 mb-4">
                    <span class="text-[#00d4ff] text-lg">ℹ</span>
                    <h2 class="text-lg font-semibold text-[#00d4ff] uppercase tracking-wider">Usage</h2>
                    <div class="flex-1 h-px bg-gradient-to-r from-[#1e3a5f] to-transparent"></div>
                </div>
                <div class="text-[#8b949e] text-sm space-y-2">
                    <p><strong class="text-[#c9d1d9]">CLI:</strong> <code class="bg-[#161b22] px-2 py-1 text-[#00ff41]">openstack-emulator --preset development</code></p>
                    <p><strong class="text-[#c9d1d9]">API:</strong> <code class="bg-[#161b22] px-2 py-1 text-[#00ff41]">POST /presets/development</code></p>
                    <p><strong class="text-[#c9d1d9]">Custom:</strong> <code class="bg-[#161b22] px-2 py-1 text-[#00ff41]">openstack-emulator --preset-file /path/to/preset.yaml</code></p>
                </div>
            </div>

            <!-- Footer -->
            <div class="mt-8 text-center text-[#4a5568] text-xs">
                <div class="mb-2">═══════════════════════════════════════════════════════════════</div>
                <div>OPENSTACK EMULATOR // RESOURCE PRESET SYSTEM</div>
                <div class="text-[#00d4ff] mt-2">From the team that builds <a href="https://waldur.com" target="_blank" class="underline hover:text-[#00ff41] transition-colors">Waldur</a></div>
                <div class="text-[#1e3a5f] mt-1">Resources are created in dependency order</div>
            </div>
        </div>

        {JS_SCRIPT}
    </body>
    </html>
    """

    return html


@router.get("/api/status")
async def api_status(request: Request) -> dict:
    """Return status as JSON for programmatic access."""
    host = request.headers.get("host", "localhost:10000").split(":")[0]
    if host == "localhost" or host == "127.0.0.1":
        check_host = "localhost"
    else:
        check_host = host

    # Check service health
    services = {}
    for service, info in SERVICES.items():
        port = info["port"] + db.port_offset
        is_healthy = await check_service_health(check_host, port)
        services[service] = {
            "name": info["name"],
            "port": port,
            "healthy": is_healthy,
        }

    # Get resource counts
    return {
        "services": services,
        "resources": {
            "servers": len(db.list_servers()),
            "volumes": len(db.list_volumes()),
            "images": len(db.list_glance_images()),
            "networks": len(db.list_networks()),
            "subnets": len(db.list_subnets()),
            "ports": len(db.list_ports()),
            "routers": len(db.list_routers()),
            "floating_ips": len(db.list_floating_ips()),
            "security_groups": len(db.list_security_groups()),
            "projects": len(db.list_projects()),
            "users": len(db.list_users()),
            "flavors": len(db.list_flavors()),
            "keypairs": len(db._keypairs),
            "snapshots": len(db.list_snapshots()),
            "volume_types": len(db.list_volume_types()),
            "load_balancers": len(db.list_load_balancers()),
            "listeners": len(db.list_listeners()),
            "pools": len(db.list_pools()),
            "health_monitors": len(db.list_health_monitors()),
            "swift_accounts": len(db.list_swift_accounts()),
            "swift_containers": len(db.list_swift_containers()),
            "swift_objects": len(db.list_swift_objects()),
            "identity_providers": len(db.list_identity_providers()),
            "federation_mappings": len(db.list_federation_mappings()),
            "federation_protocols": len(db.list_all_federation_protocols()),
            "oidc_clients": len(db.list_oidc_clients()),
            "oidc_users": len(db.list_oidc_users()),
        },
    }


# =============================================================================
# Authentication API
# =============================================================================


@router.post("/api/login")
async def api_login(request: LoginRequest) -> JSONResponse:
    """Login and create a session token with proper validation."""
    # Find the user and validate credentials
    user = db.get_user_by_name(request.username)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")

    # Validate password (simple check for emulator)
    import hashlib

    password_hash = hashlib.sha256(request.password.encode()).hexdigest()
    if user.password_hash != password_hash:
        raise HTTPException(status_code=401, detail="Invalid username or password")

    # Find the project (optional)
    project = None
    if request.project_name:
        project = db.get_project_by_name(request.project_name)
        if not project:
            raise HTTPException(status_code=401, detail="Project not found")
    else:
        project = db.get_project_by_name("admin")

    if not project:
        raise HTTPException(status_code=401, detail="Default project not found")

    # Create a token using the database
    token = db.create_token(
        user_name=user.name,
        project_name=project.name,
        domain_id=user.domain_id,
    )

    user_info = {"id": user.id, "name": user.name}
    project_info = {"id": project.id, "name": project.name}

    response = JSONResponse(
        content={
            "token": token.id,
            "user": user_info,
            "project": project_info,
        }
    )
    response.set_cookie(
        key="auth_token",
        value=token.id,
        httponly=True,
        max_age=86400,  # 24 hours
        samesite="lax",
    )
    return response


@router.post("/api/logout")
async def api_logout(auth_token: str | None = Cookie(default=None)) -> JSONResponse:
    """Logout and revoke the session token."""
    if auth_token:
        db.revoke_token(auth_token)

    response = JSONResponse(content={"message": "Logged out successfully"})
    response.delete_cookie(key="auth_token")
    return response


@router.get("/api/session")
async def api_session(auth_token: str | None = Cookie(default=None)) -> dict:
    """Get the current session information."""
    user = get_current_user(auth_token)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {"user": user}


def require_auth(auth_token: str | None) -> dict:
    """Helper to require authentication for API endpoints."""
    user = get_current_user(auth_token)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


# =============================================================================
# Management API - Servers
# =============================================================================


@router.post("/api/servers")
async def api_create_server(
    request: ServerCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new server."""
    user = require_auth(auth_token)

    # Validate flavor
    flavor = db.get_flavor(request.flavor_id)
    if not flavor:
        raise HTTPException(status_code=400, detail="Flavor not found")

    if request.network_id and not db.get_network(request.network_id):
        raise HTTPException(status_code=400, detail="Network not found")

    # Create the server using database method
    server = db.create_server(
        name=request.name,
        flavor_id=request.flavor_id,
        image_id=request.image_id or "",
        tenant_id=user["project_id"],
        user_id=user["id"],
        networks=[{"uuid": request.network_id}] if request.network_id else None,
    )

    return {"server": {"id": server.id, "name": server.name, "status": server.api_status}}


@router.delete("/api/servers/{server_id}")
async def api_delete_server(
    server_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a server."""
    require_auth(auth_token)

    if not db.delete_server(server_id):
        raise HTTPException(status_code=404, detail="Server not found")

    return {"message": "Server deleted"}


@router.post("/api/servers/{server_id}/action")
async def api_server_action(
    server_id: str,
    action: dict,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Perform an action on a server."""
    require_auth(auth_token)

    server = db.get_server(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server not found")

    action_name = action.get("action", "")
    # An operator override: it ends any task in progress, so the task cannot
    # put the server back when it finishes.
    if action_name in ("start", "reboot"):
        server.cancel_task()
        server.status = ServerStatus.ACTIVE
        server.power_state = PowerState.RUNNING
        event = "power_on" if action_name == "start" else "reboot"
    elif action_name == "stop":
        server.cancel_task()
        server.status = ServerStatus.SHUTOFF
        server.power_state = PowerState.SHUTDOWN
        event = "power_off"
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {action_name}")

    server.updated = datetime.now(timezone.utc)
    db.notify_server(server, event)
    return {"message": f"Action '{action_name}' executed"}


# =============================================================================
# Management API - Volumes
# =============================================================================


@router.post("/api/volumes")
async def api_create_volume(
    request: VolumeCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new volume."""
    user = require_auth(auth_token)

    # Create volume using database method
    volume = db.create_volume(
        name=request.name,
        size=request.size,
        project_id=user["project_id"],
        user_id=user["id"],
        description=request.description or "",
        volume_type=request.volume_type,
    )

    return {"volume": {"id": volume.id, "name": volume.name, "status": volume.status.value}}


@router.delete("/api/volumes/{volume_id}")
async def api_delete_volume(
    volume_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a volume."""
    require_auth(auth_token)

    if not db.delete_volume(volume_id):
        raise HTTPException(status_code=404, detail="Volume not found")

    return {"message": "Volume deleted"}


# =============================================================================
# Management API - Networks
# =============================================================================


@router.post("/api/networks")
async def api_create_network(
    request: NetworkCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new network."""
    user = require_auth(auth_token)

    # Create network using database method
    network = db.create_network(
        name=request.name,
        project_id=user["project_id"],
        admin_state_up=request.admin_state_up,
        shared=request.shared,
        external=request.external,
    )

    return {"network": {"id": network.id, "name": network.name, "status": network.status.value}}


@router.delete("/api/networks/{network_id}")
async def api_delete_network(
    network_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a network."""
    require_auth(auth_token)

    if not db.delete_network(network_id):
        raise HTTPException(status_code=404, detail="Network not found")

    return {"message": "Network deleted"}


# =============================================================================
# Management API - Subnets
# =============================================================================


@router.post("/api/subnets")
async def api_create_subnet(
    request: SubnetCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new subnet."""
    user = require_auth(auth_token)

    # Validate network exists
    network = db.get_network(request.network_id)
    if not network:
        raise HTTPException(status_code=400, detail="Network not found")

    # Create subnet using database method
    subnet = db.create_subnet(
        network_id=request.network_id,
        cidr=request.cidr,
        project_id=user["project_id"],
        name=request.name or "",
        ip_version=request.ip_version,
        gateway_ip=request.gateway_ip,
        enable_dhcp=request.enable_dhcp,
    )

    if not subnet:
        raise HTTPException(status_code=500, detail="Failed to create subnet")

    return {"subnet": {"id": subnet.id, "name": subnet.name, "cidr": subnet.cidr}}


@router.delete("/api/subnets/{subnet_id}")
async def api_delete_subnet(
    subnet_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a subnet."""
    require_auth(auth_token)

    if not db.delete_subnet(subnet_id):
        raise HTTPException(status_code=404, detail="Subnet not found")

    return {"message": "Subnet deleted"}


# =============================================================================
# Management API - Ports
# =============================================================================


@router.delete("/api/ports/{port_id}")
async def api_delete_port(
    port_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a port."""
    require_auth(auth_token)

    if not db.delete_port(port_id):
        raise HTTPException(status_code=404, detail="Port not found")

    return {"message": "Port deleted"}


# =============================================================================
# Management API - Routers
# =============================================================================


@router.post("/api/routers")
async def api_create_router(
    request: RouterCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new router."""
    user = require_auth(auth_token)

    external_gateway_info = None
    if request.external_network_id:
        network = db.get_network(request.external_network_id)
        if not network or not network.external:
            raise HTTPException(status_code=400, detail="External network not found")
        external_gateway_info = {"network_id": request.external_network_id}

    # Create router using database method
    router_obj = db.create_router(
        name=request.name,
        project_id=user["project_id"],
        admin_state_up=request.admin_state_up,
        external_gateway_info=external_gateway_info,
    )

    return {
        "router": {"id": router_obj.id, "name": router_obj.name, "status": router_obj.status.value}
    }


@router.delete("/api/routers/{router_id}")
async def api_delete_router(
    router_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a router."""
    require_auth(auth_token)

    if db.delete_router(router_id) != "deleted":
        raise HTTPException(status_code=404, detail="Router not found")

    return {"message": "Router deleted"}


# =============================================================================
# Management API - Floating IPs
# =============================================================================


@router.post("/api/floating_ips")
async def api_create_floating_ip(
    request: FloatingIPCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Allocate a new floating IP."""
    user = require_auth(auth_token)

    # Validate external network
    network = db.get_network(request.floating_network_id)
    if not network or not network.external:
        raise HTTPException(status_code=400, detail="External network not found")

    # Create floating IP using database method
    try:
        floating_ip = db.create_floating_ip(
            floating_network_id=request.floating_network_id,
            project_id=user["project_id"],
            port_id=request.port_id,
        )
    except IpAddressGenerationFailureError as exc:
        # Same contract as the Neutron endpoint: an exhausted pool is a conflict,
        # not a server error. Without this the management UI answers 500.
        raise HTTPException(
            status_code=409,
            detail=f"No more IP addresses available on network {exc.network_id}.",
        ) from exc

    if not floating_ip:
        raise HTTPException(status_code=400, detail="Failed to allocate floating IP")

    return {
        "floating_ip": {
            "id": floating_ip.id,
            "floating_ip_address": floating_ip.floating_ip_address,
            "status": floating_ip.status.value,
        }
    }


@router.delete("/api/floating_ips/{floating_ip_id}")
async def api_delete_floating_ip(
    floating_ip_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a floating IP."""
    require_auth(auth_token)

    if not db.delete_floating_ip(floating_ip_id):
        raise HTTPException(status_code=404, detail="Floating IP not found")

    return {"message": "Floating IP deleted"}


# =============================================================================
# Management API - Security Groups
# =============================================================================


@router.post("/api/security_groups")
async def api_create_security_group(
    request: SecurityGroupCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new security group."""
    user = require_auth(auth_token)

    # Create security group using database method
    security_group = db.create_security_group(
        name=request.name,
        project_id=user["project_id"],
        description=request.description or "",
    )

    return {
        "security_group": {
            "id": security_group.id,
            "name": security_group.name,
            "description": security_group.description,
        }
    }


@router.delete("/api/security_groups/{security_group_id}")
async def api_delete_security_group(
    security_group_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a security group."""
    require_auth(auth_token)

    sg = db.get_security_group(security_group_id)
    if not sg:
        raise HTTPException(status_code=404, detail="Security group not found")

    if sg.name == "default":
        raise HTTPException(status_code=400, detail="Cannot delete default security group")

    try:
        deleted = db.delete_security_group(security_group_id)
    except SecurityGroupInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Security group not found")

    return {"message": "Security group deleted"}


# =============================================================================
# Management API - Projects
# =============================================================================


@router.post("/api/projects")
async def api_create_project(
    request: ProjectCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new project."""
    require_auth(auth_token)

    # Check if project name already exists
    existing = db.get_project_by_name(request.name)
    if existing:
        raise HTTPException(status_code=400, detail="Project name already exists")

    # Create project using database method
    project = db.create_project(
        name=request.name,
        description=request.description or "",
        enabled=request.enabled,
    )

    return {"project": {"id": project.id, "name": project.name, "enabled": project.enabled}}


@router.delete("/api/projects/{project_id}")
async def api_delete_project(
    project_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a project."""
    require_auth(auth_token)

    project = db.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.name == "admin":
        raise HTTPException(status_code=400, detail="Cannot delete admin project")

    if not db.delete_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")

    return {"message": "Project deleted"}


# =============================================================================
# Management API - Users
# =============================================================================


@router.post("/api/users")
async def api_create_user(
    request: UserCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new user."""
    require_auth(auth_token)

    # Check if username already exists
    existing = db.get_user_by_name(request.name)
    if existing:
        raise HTTPException(status_code=400, detail="Username already exists")

    # Create user using database method
    new_user = db.create_user(
        name=request.name,
        password=request.password,
        email=request.email or "",
        enabled=request.enabled,
    )

    return {"user": {"id": new_user.id, "name": new_user.name, "enabled": new_user.enabled}}


@router.delete("/api/users/{user_id}")
async def api_delete_user(
    user_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a user."""
    require_auth(auth_token)

    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.name == "admin":
        raise HTTPException(status_code=400, detail="Cannot delete admin user")

    if not db.delete_user(user_id):
        raise HTTPException(status_code=404, detail="User not found")

    return {"message": "User deleted"}


# =============================================================================
# Management API - Images
# =============================================================================


@router.post("/api/images")
async def api_create_image(
    request: ImageCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new image."""
    user = require_auth(auth_token)

    # Map string visibility to enum
    visibility_map = {
        "public": ImageVisibility.PUBLIC,
        "private": ImageVisibility.PRIVATE,
        "shared": ImageVisibility.SHARED,
        "community": ImageVisibility.COMMUNITY,
    }
    visibility = visibility_map.get(request.visibility, ImageVisibility.PUBLIC)

    # Create image using database method
    image = db.create_glance_image(
        name=request.name,
        owner=user["project_id"],
        visibility=visibility,
    )

    return {"image": {"id": image.id, "name": image.name, "status": image.status.value}}


@router.delete("/api/images/{image_id}")
async def api_delete_image(
    image_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete an image."""
    require_auth(auth_token)

    if not db.delete_glance_image(image_id):
        raise HTTPException(status_code=404, detail="Image not found")

    return {"message": "Image deleted"}


# =============================================================================
# Management API - Flavors
# =============================================================================


@router.delete("/api/flavors/{flavor_id}")
async def api_delete_flavor(
    flavor_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a flavor."""
    require_auth(auth_token)

    if not db.delete_flavor(flavor_id):
        raise HTTPException(status_code=404, detail="Flavor not found")

    return {"message": "Flavor deleted"}


# =============================================================================
# Management API - Keypairs
# =============================================================================


@router.delete("/api/keypairs/{keypair_name}")
async def api_delete_keypair(
    keypair_name: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a keypair."""
    require_auth(auth_token)

    if keypair_name not in db._keypairs:
        raise HTTPException(status_code=404, detail="Keypair not found")

    del db._keypairs[keypair_name]
    return {"message": "Keypair deleted"}


# =============================================================================
# Management API - Snapshots
# =============================================================================


@router.post("/api/snapshots")
async def api_create_snapshot(
    request: SnapshotCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new snapshot."""
    user = require_auth(auth_token)

    # Validate volume exists
    volume = db.get_volume(request.volume_id)
    if not volume:
        raise HTTPException(status_code=400, detail="Volume not found")

    # Create snapshot using database method
    snapshot = db.create_snapshot(
        volume_id=request.volume_id,
        name=request.name,
        project_id=user["project_id"],
        user_id=user["id"],
        description=request.description or "",
    )

    if not snapshot:
        raise HTTPException(status_code=400, detail="Failed to create snapshot")

    return {"snapshot": {"id": snapshot.id, "name": snapshot.name, "status": snapshot.status.value}}


@router.delete("/api/snapshots/{snapshot_id}")
async def api_delete_snapshot(
    snapshot_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a snapshot."""
    require_auth(auth_token)

    if not db.delete_snapshot(snapshot_id):
        raise HTTPException(status_code=404, detail="Snapshot not found")

    return {"message": "Snapshot deleted"}


# =============================================================================
# Management API - Volume Types
# =============================================================================


@router.post("/api/volume_types")
async def api_create_volume_type(
    request: VolumeTypeCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new volume type."""
    require_auth(auth_token)

    # Create volume type using database method
    volume_type = db.create_volume_type(
        name=request.name,
        description=request.description or "",
        is_public=request.is_public,
        extra_specs={},  # Can be extended later
    )

    return {"message": f"Volume type '{volume_type.name}' created", "id": volume_type.id}


@router.delete("/api/volume_types/{volume_type_id}")
async def api_delete_volume_type(
    volume_type_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a volume type."""
    require_auth(auth_token)

    if not db.delete_volume_type(volume_type_id):
        raise HTTPException(status_code=404, detail="Volume type not found")

    return {"message": "Volume type deleted"}


# =============================================================================
# Management API - Octavia (Load Balancers)
# =============================================================================


@router.post("/api/loadbalancers")
async def api_create_load_balancer(
    request: LoadBalancerCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new load balancer."""
    user = require_auth(auth_token)

    lb = db.create_load_balancer(
        name=request.name,
        project_id=user["project_id"],
        vip_subnet_id=request.vip_subnet_id,
        description=request.description or "",
        admin_state_up=request.admin_state_up,
        provider=request.provider,
    )

    return {
        "loadbalancer": {
            "id": lb.id,
            "name": lb.name,
            "provisioning_status": lb.provisioning_status.value,
        }
    }


@router.delete("/api/loadbalancers/{loadbalancer_id}")
async def api_delete_load_balancer(
    loadbalancer_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a load balancer."""
    require_auth(auth_token)

    if not db.delete_load_balancer(loadbalancer_id):
        raise HTTPException(status_code=404, detail="Load balancer not found")

    return {"message": "Load balancer deleted"}


@router.post("/api/listeners")
async def api_create_listener(
    request: ListenerCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new listener."""
    user = require_auth(auth_token)

    # Validate load balancer exists
    lb = db.get_load_balancer(request.loadbalancer_id)
    if not lb:
        raise HTTPException(status_code=400, detail="Load balancer not found")

    listener = db.create_listener(
        name=request.name,
        loadbalancer_id=request.loadbalancer_id,
        protocol=request.protocol,
        protocol_port=request.protocol_port,
        project_id=user["project_id"],
        description=request.description or "",
        admin_state_up=request.admin_state_up,
        connection_limit=request.connection_limit,
    )

    if not listener:
        raise HTTPException(status_code=500, detail="Failed to create listener")

    return {
        "listener": {
            "id": listener.id,
            "name": listener.name,
            "provisioning_status": listener.provisioning_status.value,
        }
    }


@router.delete("/api/listeners/{listener_id}")
async def api_delete_listener(
    listener_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a listener."""
    require_auth(auth_token)

    if not db.delete_listener(listener_id):
        raise HTTPException(status_code=404, detail="Listener not found")

    return {"message": "Listener deleted"}


@router.post("/api/pools")
async def api_create_pool(
    request: PoolCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new pool."""
    user = require_auth(auth_token)

    # Validate listener exists if provided
    if request.listener_id:
        listener = db.get_listener(request.listener_id)
        if not listener:
            raise HTTPException(status_code=400, detail="Listener not found")

    pool = db.create_pool(
        name=request.name,
        protocol=request.protocol,
        lb_algorithm=request.lb_algorithm,
        project_id=user["project_id"],
        loadbalancer_id=request.loadbalancer_id,
        listener_id=request.listener_id,
        description=request.description or "",
        admin_state_up=request.admin_state_up,
    )

    if not pool:
        raise HTTPException(status_code=500, detail="Failed to create pool")

    return {
        "pool": {
            "id": pool.id,
            "name": pool.name,
            "provisioning_status": pool.provisioning_status.value,
        }
    }


@router.delete("/api/pools/{pool_id}")
async def api_delete_pool(
    pool_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a pool."""
    require_auth(auth_token)

    if not db.delete_pool(pool_id):
        raise HTTPException(status_code=404, detail="Pool not found")

    return {"message": "Pool deleted"}


@router.post("/api/healthmonitors")
async def api_create_health_monitor(
    request: HealthMonitorCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new health monitor."""
    user = require_auth(auth_token)

    # Validate pool exists
    pool = db.get_pool(request.pool_id)
    if not pool:
        raise HTTPException(status_code=400, detail="Pool not found")

    monitor = db.create_health_monitor(
        pool_id=request.pool_id,
        type=request.type,
        delay=request.delay,
        timeout=request.timeout,
        max_retries=request.max_retries,
        project_id=user["project_id"],
        name=request.name or "",
        http_method=request.http_method,
        url_path=request.url_path,
        expected_codes=request.expected_codes,
        admin_state_up=request.admin_state_up,
    )

    if not monitor:
        raise HTTPException(
            status_code=400, detail="Failed to create health monitor (pool may already have one)"
        )

    return {
        "healthmonitor": {
            "id": monitor.id,
            "name": monitor.name,
            "provisioning_status": monitor.provisioning_status.value,
        }
    }


@router.delete("/api/healthmonitors/{healthmonitor_id}")
async def api_delete_health_monitor(
    healthmonitor_id: str,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Delete a health monitor."""
    require_auth(auth_token)

    if not db.delete_health_monitor(healthmonitor_id):
        raise HTTPException(status_code=404, detail="Health monitor not found")

    return {"message": "Health monitor deleted"}


@router.post("/api/members")
async def api_create_pool_member(
    request: PoolMemberCreateRequest,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Create a new pool member."""
    user = require_auth(auth_token)

    # Validate pool exists
    pool = db.get_pool(request.pool_id)
    if not pool:
        raise HTTPException(status_code=400, detail="Pool not found")

    member = db.create_pool_member(
        pool_id=request.pool_id,
        address=request.address,
        protocol_port=request.protocol_port,
        project_id=user["project_id"],
        name=request.name or "",
        weight=request.weight,
        subnet_id=request.subnet_id,
        admin_state_up=request.admin_state_up,
    )

    if not member:
        raise HTTPException(status_code=500, detail="Failed to create pool member")

    return {
        "member": {
            "id": member.id,
            "name": member.name,
            "address": member.address,
            "provisioning_status": member.provisioning_status.value,
        }
    }


# =============================================================================
# Management API - Scenarios
# =============================================================================


class ScenarioLoadRequest(BaseModel):
    """Request to set load level."""

    level: int


@router.post("/api/scenarios/{scenario_id}/enable")
async def api_enable_scenario(scenario_id: str) -> dict:
    """Enable a scenario."""
    scenario = scenario_manager.enable_scenario(scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    return {"message": f"Scenario '{scenario.name}' enabled"}


@router.post("/api/scenarios/{scenario_id}/disable")
async def api_disable_scenario(scenario_id: str) -> dict:
    """Disable a scenario."""
    scenario = scenario_manager.disable_scenario(scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    return {"message": f"Scenario '{scenario.name}' disabled"}


@router.post("/api/scenarios/reset")
async def api_reset_scenarios() -> dict:
    """Reset all scenarios."""
    scenario_manager.reset()
    return {"message": "All scenarios disabled"}


@router.post("/api/scenarios/preset/{preset_name}")
async def api_apply_preset(preset_name: str) -> dict:
    """Apply a scenario preset (enables multiple related scenarios)."""
    preset_configs = {
        "healthy": {
            "description": "All systems nominal",
            "scenarios": [],
        },
        "degraded": {
            "description": "Degraded performance - slow responses",
            "scenarios": ["light_load", "database_slow"],
        },
        "storage_crisis": {
            "description": "Storage infrastructure problems",
            "scenarios": ["slow_storage_backend", "cinder_disk_full", "cinder_slow"],
        },
        "network_trouble": {
            "description": "Network infrastructure issues",
            "scenarios": ["neutron_network_partition", "neutron_slow"],
        },
        "overloaded": {
            "description": "System overload - multiple bottlenecks",
            "scenarios": ["heavy_load", "rabbitmq_unstable", "database_slow"],
        },
        "meltdown": {
            "description": "Complete infrastructure meltdown",
            "scenarios": [
                "cascading_failure",
                "rabbitmq_down",
                "quota_exceeded",
                "keystone_overloaded",
            ],
        },
    }

    if preset_name not in preset_configs:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown preset: {preset_name}. Available: {list(preset_configs.keys())}",
        )

    config = preset_configs[preset_name]

    # Reset all scenarios first
    scenario_manager.reset()

    # Enable the preset's scenarios
    for scenario_id in config["scenarios"]:
        scenario_manager.enable_scenario(scenario_id)

    return {
        "message": f"Preset '{preset_name}' applied: {config['description']}",
        "count": len(config["scenarios"]),
    }


@router.post("/api/scenarios/load")
async def api_set_load_level(request: ScenarioLoadRequest) -> dict:
    """Set system load level (0-100%)."""
    from emulator.core.scenarios import (
        DelayDistribution,
        FailureType,
        LoadProfile,
        Scenario,
    )

    level = request.level

    # Disable existing load level scenario
    scenario_id = "load_level_all"
    scenario_manager.disable_scenario(scenario_id)

    if level == 0:
        return {"message": "Load level set to 0%"}

    # Calculate delays based on level
    min_delay = int(level * 20)  # 0-2000ms
    max_delay = int(level * 100)  # 0-10000ms
    timeout_prob = max(0, (level - 80) / 100)
    spike_prob = level / 200

    # Create or update the load level scenario
    existing = scenario_manager.get_scenario(scenario_id)
    if existing:
        scenario_manager.unregister_scenario(scenario_id)

    scenario = Scenario(
        id=scenario_id,
        name=f"Load Level {level}%",
        description=f"System load at {level}%",
        category=ScenarioCategory.PERFORMANCE,
        failure_type=FailureType.SLOW_RESPONSE,
        target_service=None,
        load_profile=LoadProfile(
            min_delay_ms=min_delay,
            max_delay_ms=max_delay,
            distribution=DelayDistribution.NORMAL,
            spike_probability=spike_prob,
            spike_multiplier=2.0,
            timeout_probability=timeout_prob,
        ),
        builtin=False,
    )

    scenario_manager.register_scenario(scenario)
    scenario_manager.enable_scenario(scenario_id)

    return {"message": f"Load level set to {level}%"}


# Resource preset API endpoints
@router.get("/api/resource-presets")
async def api_list_resource_presets() -> dict:
    """List available resource presets."""
    loader = PresetLoader(db)
    presets = loader.list_available_presets()
    return {
        "presets": presets,
        "count": len(presets),
    }


class InlinePresetRequest(BaseModel):
    """A preset given in full, as a built-in preset file would hold it."""

    config: dict
    #: Wipe the cloud back to a fresh start before loading.
    reset: bool = False


@router.post("/api/resource-presets/load/inline")
async def api_load_inline_preset(
    body: InlinePresetRequest,
    request: Request,
    auth_token: str | None = Cookie(default=None),
) -> dict:
    """Load a preset sent in the request, optionally into a freshly reset cloud.

    This is how a client seeds a running emulator with a cloud it describes
    itself, for instance one mirroring the backend IDs it already stores. As it
    can wipe everything, it takes an admin token: the status UI's session
    cookie, or a Keystone token in ``X-Auth-Token``. A reset revokes every
    token, that one included, so clients authenticate again afterwards.
    """
    token = validate_token_simple(
        request.headers.get("X-Auth-Token") or auth_token, "Status UI presets"
    )
    if not token.is_admin:
        raise HTTPException(status_code=403, detail="Loading a preset needs an admin token")

    if body.reset:
        db.reset()
    result = PresetLoader(db).load_preset_from_dict(body.config)
    if not result.success or result.errors:
        raise HTTPException(
            status_code=400,
            detail={
                "message": f"Failed to load preset '{result.preset_name}'",
                "errors": result.errors,
                "resources_created": result.resources_created,
            },
        )
    return {
        "message": f"Preset '{result.preset_name}' loaded successfully",
        "preset_name": result.preset_name,
        "reset": body.reset,
        "resources_created": result.resources_created,
        "total_resources": result.resource_count,
    }


@router.post("/api/resource-presets/{preset_name}")
async def api_load_resource_preset(preset_name: str) -> dict:
    """Load a resource preset by name."""
    loader = PresetLoader(db)
    result = loader.load_preset_by_name(preset_name)

    if not result.success:
        raise HTTPException(
            status_code=400,
            detail={
                "message": f"Failed to load preset '{preset_name}'",
                "errors": result.errors,
            },
        )

    return {
        "message": f"Preset '{preset_name}' loaded successfully",
        "preset_name": result.preset_name,
        "resources_created": result.resources_created,
        "total_resources": result.resource_count,
        "errors": result.errors,
    }


@router.get("/api/resource-presets/{preset_name}/preview")
async def api_preview_resource_preset(preset_name: str) -> dict:
    """Preview a resource preset without loading it."""
    import yaml  # type: ignore[import-untyped]

    loader = PresetLoader(db)
    preset_path = loader.BUILTIN_PRESETS_DIR / f"{preset_name}.yaml"

    if not preset_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Preset '{preset_name}' not found",
        )

    with open(preset_path) as f:
        config = yaml.safe_load(f)

    # Count resources
    resource_counts: dict[str, int] = {}
    if "keystone" in config:
        resource_counts["projects"] = len(config["keystone"].get("projects", []))
    if "glance" in config:
        resource_counts["images"] = len(config["glance"].get("images", []))
    if "neutron" in config:
        neutron = config["neutron"]
        resource_counts["networks"] = len(neutron.get("networks", []))
        resource_counts["routers"] = len(neutron.get("routers", []))
        resource_counts["security_groups"] = len(neutron.get("security_groups", []))
    if "nova" in config:
        resource_counts["servers"] = len(config["nova"].get("servers", []))
        resource_counts["keypairs"] = len(config["nova"].get("keypairs", []))
    if "cinder" in config:
        resource_counts["volumes"] = len(config["cinder"].get("volumes", []))
        resource_counts["snapshots"] = len(config["cinder"].get("snapshots", []))
    if "octavia" in config:
        resource_counts["load_balancers"] = len(config["octavia"].get("load_balancers", []))

    return {
        "preset_name": config.get("name", preset_name),
        "description": config.get("description", ""),
        "resource_counts": resource_counts,
    }
