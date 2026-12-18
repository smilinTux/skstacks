#!/usr/bin/env python3

# Copyright (C) 2025 S&K Holding QT (Quantum Technologies)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
SKStacks Error Pages Server
Serves custom error pages: status code, title and a friendly message.

ERROR_PAGES_DEBUG=on (off by default) adds a collapsible debug panel with
container, node and cluster details read from a read-only Docker API proxy
(SOCKET_PROXY_URL). Every visitor who gets an error page can read that panel,
so leave it off on anything reachable from the internet. With it off, no
Docker API call is made and the page carries no panel markup at all.
"""

import html as html_lib
import os
import json
import re
import socket
import subprocess
import time
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import urllib.request
import urllib.error

def debug_enabled():
    """True only when ERROR_PAGES_DEBUG is explicitly on."""
    return os.getenv('ERROR_PAGES_DEBUG', 'off').strip().lower() in ('on', 'true', 'yes', '1')


# Docker Socket Proxy Configuration
def get_socket_proxy_url():
    """The read-only Docker API proxy this service is given, or '' when it has none."""
    return os.getenv('SOCKET_PROXY_URL', '').strip()

def docker_api_request(endpoint):
    """GET from the docker-socket-proxy. Never called with the debug panel off."""
    base = get_socket_proxy_url()
    if not debug_enabled() or not base:
        return None
    try:
        req = urllib.request.Request(f"{base}{endpoint}")
        with urllib.request.urlopen(req, timeout=2) as response:
            return json.loads(response.read().decode('utf-8'))
    except Exception as e:
        return None

# Error messages mapping
ERROR_MESSAGES = {
    '400': {
        'title': 'Bad Request',
        'message': 'The request was invalid or malformed. Please check your input and try again.'
    },
    '401': {
        'title': 'Unauthorized',
        'message': 'Authentication is required to access this resource. Please log in and try again.'
    },
    '403': {
        'title': 'Access Forbidden',
        'message': 'You don\'t have permission to access this resource. This may be due to security restrictions or access control policies.'
    },
    '404': {
        'title': 'Page Not Found',
        'message': 'The page you\'re looking for doesn\'t exist. It may have been moved, deleted, or the URL might be incorrect.'
    },
    '405': {
        'title': 'Method Not Allowed',
        'message': 'The HTTP method used is not allowed for this resource.'
    },
    '408': {
        'title': 'Request Timeout',
        'message': 'The request took too long to complete. Please try again.'
    },
    '409': {
        'title': 'Conflict',
        'message': 'The request conflicts with the current state of the resource.'
    },
    '429': {
        'title': 'Too Many Requests',
        'message': 'You have made too many requests. Please wait a moment and try again.'
    },
    '500': {
        'title': 'Internal Server Error',
        'message': 'Something went wrong on our end. Our team has been notified and is working to fix the issue.'
    },
    '502': {
        'title': 'Bad Gateway',
        'message': 'The server received an invalid response from an upstream server. Please try again later.'
    },
    '503': {
        'title': 'Service Unavailable',
        'message': 'The service is temporarily unavailable. This is usually due to maintenance or high load. Please try again later.'
    },
    '504': {
        'title': 'Gateway Timeout',
        'message': 'The server did not receive a timely response from an upstream server. Please try again later.'
    }
}

# A status code we are willing to echo back into the page.
STATUS_RE = re.compile(r'[45][0-9][0-9]')

# Everything between these markers in error.html is the debug panel (its CSS,
# markup and script); it is cut out when the panel is off.
DEBUG_BLOCK_RE = re.compile(
    r'[ \t]*(?:<!--|/\*) debug-panel (?:-->|\*/).*?(?:<!--|/\*) /debug-panel (?:-->|\*/)[ \t]*\n?',
    re.S)

# Default error message
DEFAULT_ERROR = {
    'title': 'Error',
    'message': 'An error occurred while processing your request.'
}


def get_container_info():
    """Get Docker container information"""
    info = {
        'container_id': 'unknown',
        'container_name': 'unknown',
        'service_name': 'unknown',
        'container_image': 'unknown',
        'hostname': socket.gethostname()
    }
    
    try:
        # Try to read container ID from /proc/self/cgroup
        with open('/proc/self/cgroup', 'r') as f:
            for line in f:
                if 'docker' in line or 'containerd' in line:
                    parts = line.strip().split('/')
                    if len(parts) > 2:
                        container_id = parts[-1].split('-')[0]
                        if len(container_id) == 64:
                            info['container_id'] = container_id[:12]
                            break
        
        # Try to get container name from hostname (Docker Swarm format)
        hostname = socket.gethostname()
        if '.' in hostname:
            # Format: service_name.task_id.slot_id
            parts = hostname.split('.')
            info['service_name'] = parts[0]
            info['container_name'] = hostname
        
        # Try to get image from environment or /proc/self/environ
        if os.path.exists('/proc/self/environ'):
            with open('/proc/self/environ', 'r') as f:
                env_data = f.read()
                if 'IMAGE=' in env_data:
                    for line in env_data.split('\0'):
                        if line.startswith('IMAGE='):
                            info['container_image'] = line.split('=', 1)[1]
                            break
    except Exception as e:
        pass
    
    return info


def get_node_info():
    """Get Docker Swarm node information using docker-socket-proxy"""
    info = {
        'node_id': 'unknown',
        'node_hostname': socket.gethostname(),
        'node_role': 'unknown',
        'node_labels': '{}',
        'node_address': 'unknown',
        'node_name': 'unknown'  # Extract node label (e.g., node01, node02, etc.)
    }
    
    try:
        container_hostname = socket.gethostname()

        # NODE_ID comes from the Swarm template {{.Node.ID}} in the stack file,
        # so no container inspect (CONTAINERS) is needed to find this node.
        node_id = os.getenv('NODE_ID', '').strip()
        if node_id:
            node_data = docker_api_request(f'/nodes/{node_id}')
            if node_data:
                desc = node_data.get('Description', {})
                spec = node_data.get('Spec', {})

                info['node_id'] = node_id[:12] if len(node_id) > 12 else node_id
                info['node_hostname'] = desc.get('Hostname', container_hostname)

                # Get role
                if 'ManagerStatus' in node_data:
                    info['node_role'] = 'manager'
                else:
                    info['node_role'] = 'worker'

                # Get labels
                labels = spec.get('Labels', {})
                info['node_labels'] = json.dumps(labels, indent=2)

                # Extract node name from labels (e.g., node=node01)
                if 'node' in labels:
                    info['node_name'] = labels['node']

                # Get address
                if 'Address' in desc:
                    info['node_address'] = desc['Address']
                return info

        # Fallback: Get all nodes and find matching one
        nodes_data = docker_api_request('/nodes')
        if nodes_data:
            matched_node = None
            
            # First, try to match by hostname
            for node in nodes_data:
                desc = node.get('Description', {})
                node_hostname = desc.get('Hostname', '')
                if node_hostname in container_hostname or container_hostname in node_hostname:
                    matched_node = node
                    break
            
            # If no match, use first node with 'node' label
            if not matched_node:
                for node in nodes_data:
                    spec = node.get('Spec', {})
                    labels = spec.get('Labels', {})
                    if 'node' in labels:
                        matched_node = node
                        break
            
            # If still no match, use first node
            if not matched_node and nodes_data:
                matched_node = nodes_data[0]
            
            if matched_node:
                desc = matched_node.get('Description', {})
                spec = matched_node.get('Spec', {})
                labels = spec.get('Labels', {})
                
                info['node_id'] = matched_node.get('ID', 'unknown')[:12]
                info['node_hostname'] = desc.get('Hostname', container_hostname)
                
                # Get role
                if 'ManagerStatus' in matched_node:
                    info['node_role'] = 'manager'
                else:
                    info['node_role'] = 'worker'
                
                info['node_labels'] = json.dumps(labels, indent=2)
                
                # Extract node name from labels
                if 'node' in labels:
                    info['node_name'] = labels['node']
                
                # Get address
                if 'Address' in desc:
                    info['node_address'] = desc['Address']
    except Exception as e:
        pass
    
    return info


def get_cluster_info():
    """Get comprehensive cluster information using docker-socket-proxy"""
    # No /swarm (it returns the join tokens), no /volumes, no /containers:
    # the proxy does not allow them, and the panel does not show them.
    cluster_info = {
        'all_nodes': [],
        'all_services': [],
        'all_stacks': [],
        'all_networks': []
    }
    
    try:
        # Get all nodes
        nodes_data = docker_api_request('/nodes')
        if nodes_data:
            for node in nodes_data:
                desc = node.get('Description', {})
                spec = node.get('Spec', {})
                status = node.get('Status', {})
                labels = spec.get('Labels', {})
                
                node_info = {
                    'id': node.get('ID', 'unknown')[:12],
                    'hostname': desc.get('Hostname', 'unknown'),
                    'role': 'manager' if 'ManagerStatus' in node else 'worker',
                    'status': status.get('State', 'unknown'),
                    'availability': spec.get('Availability', 'unknown'),
                    'node_name': labels.get('node', 'unknown'),
                    'address': desc.get('Address', 'unknown'),
                    'platform': desc.get('Platform', {}).get('Architecture', 'unknown')
                }
                cluster_info['all_nodes'].append(node_info)
        
        # Get all services
        services_data = docker_api_request('/services')
        if services_data:
            for service in services_data:
                spec = service.get('Spec', {})
                service_info = {
                    'id': service.get('ID', 'unknown')[:12],
                    'name': spec.get('Name', 'unknown'),
                    'mode': 'replicated' if spec.get('Mode', {}).get('Replicated') else 'global',
                    'replicas': spec.get('Mode', {}).get('Replicated', {}).get('Replicas', 'N/A'),
                    'image': spec.get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', 'unknown')
                }
                cluster_info['all_services'].append(service_info)
        
        # Get all networks
        networks_data = docker_api_request('/networks')
        if networks_data:
            for network in networks_data:
                network_info = {
                    'id': network.get('Id', 'unknown')[:12],
                    'name': network.get('Name', 'unknown'),
                    'driver': network.get('Driver', 'unknown'),
                    'scope': network.get('Scope', 'unknown'),
                    'internal': network.get('Internal', False)
                }
                cluster_info['all_networks'].append(network_info)
        
        # Extract stack names from services (services are named like stack-name_service-name)
        stacks = set()
        for service in cluster_info['all_services']:
            service_name = service.get('name', '')
            if '_' in service_name:
                stack_name = service_name.split('_')[0]
                stacks.add(stack_name)
        cluster_info['all_stacks'] = sorted(list(stacks))
        
    except Exception as e:
        pass
    
    return cluster_info


def get_system_metrics():
    """Get system metrics"""
    info = {
        'uptime': 'unknown',
        'memory_usage': 'unknown',
        'cpu_usage': 'unknown'
    }
    
    try:
        import psutil  # only the debug panel needs it

        # Uptime
        uptime_seconds = time.time() - psutil.boot_time()
        hours = int(uptime_seconds // 3600)
        minutes = int((uptime_seconds % 3600) // 60)
        info['uptime'] = f'{hours}h {minutes}m'
        
        # Memory
        memory = psutil.virtual_memory()
        info['memory_usage'] = f'{memory.percent:.1f}% ({memory.used / (1024**3):.2f} GB / {memory.total / (1024**3):.2f} GB)'
        
        # CPU
        cpu_percent = psutil.cpu_percent(interval=0.1)
        info['cpu_usage'] = f'{cpu_percent:.1f}%'
    except Exception as e:
        pass
    
    return info


def get_env_info():
    """Get environment information"""
    return {
        'app_env': os.getenv('APP_ENV', 'unknown'),
        'cluster_name': os.getenv('CLUSTERNAME', 'unknown'),
        'domain': os.getenv('DOMAIN', 'unknown')
    }


class ErrorPageHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        """Handle GET requests"""
        parsed_path = urlparse(self.path)
        query_params = parse_qs(parsed_path.query)
        
        # Extract status code from query parameter
        status_code = query_params.get('status', [None])[0]
        if isinstance(status_code, list):
            status_code = status_code[0] if status_code else None
        
        # Handle /error/{status} format
        if status_code is None and parsed_path.path.startswith('/error/'):
            status_code = parsed_path.path.split('/')[-1]
        
        # Default to 404 for catch-all routes (no status code specified), and
        # for anything that is not a 4xx or 5xx status (it is echoed in the page).
        if status_code is None or not STATUS_RE.fullmatch(status_code):
            status_code = '404'
        
        # Get error message
        error_info = ERROR_MESSAGES.get(status_code, DEFAULT_ERROR)

        template_path = '/app/error.html'
        if not os.path.exists(template_path):
            template_path = os.path.join(os.path.dirname(__file__), 'error.html')

        if not debug_enabled():
            # Status, title and message only: nothing about the host, the
            # cluster or the request, and no panel markup.
            try:
                with open(template_path, 'r') as f:
                    html = DEBUG_BLOCK_RE.sub('', f.read())
                html = html.replace('{{ status_code }}', status_code)
                html = html.replace('{{ error_title }}', error_info['title'])
                html = html.replace('{{ error_message }}', error_info['message'])
                self._send(int(status_code), 'text/html; charset=utf-8', html)
            except Exception:
                self._send(500, 'text/plain; charset=utf-8', 'Error generating error page')
            return

        # Gather all debug information
        container_info = get_container_info()
        node_info = get_node_info()
        system_metrics = get_system_metrics()
        env_info = get_env_info()
        cluster_info = get_cluster_info()  # Comprehensive cluster information
        
        # Get request information (client-supplied, so escaped before it is put in the page)
        esc = html_lib.escape
        client_ip = esc(self.headers.get('X-Real-Ip') or self.headers.get('X-Forwarded-For') or self.client_address[0])
        user_agent = esc(self.headers.get('User-Agent', 'Unknown'))
        request_method = esc(self.command)
        request_path = esc(parsed_path.path)
        timestamp = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')
        
        # Build debug JSON
        debug_data = {
            'request': {
                'status_code': status_code,
                'path': request_path,
                'method': request_method,
                'client_ip': client_ip,
                'user_agent': user_agent,
                'timestamp': timestamp
            },
            'container': container_info,
            'node': {
                'node_id': node_info['node_id'],
                'node_hostname': node_info['node_hostname'],
                'node_role': node_info['node_role'],
                'node_name': node_info['node_name'],  # Node label (e.g., node01)
                'node_labels': json.loads(node_info['node_labels']) if node_info['node_labels'] != '{}' else {},
                'node_address': node_info['node_address']
            },
            'system': system_metrics,
            'environment': env_info,
            'cluster': cluster_info  # Comprehensive cluster information
        }
        
        # Load and render HTML template
        try:
            with open(template_path, 'r') as f:
                html = f.read()
            
            # Replace template variables
            html = html.replace('{{ status_code }}', status_code)
            html = html.replace('{{ error_title }}', error_info['title'])
            html = html.replace('{{ error_message }}', error_info['message'])
            html = html.replace('{{ request_path }}', request_path)
            html = html.replace('{{ request_method }}', request_method)
            html = html.replace('{{ client_ip }}', client_ip)
            html = html.replace('{{ user_agent }}', user_agent)
            html = html.replace('{{ timestamp }}', timestamp)
            html = html.replace('{{ container_id }}', container_info['container_id'])
            html = html.replace('{{ container_name }}', container_info['container_name'])
            html = html.replace('{{ service_name }}', container_info['service_name'])
            html = html.replace('{{ container_image }}', container_info['container_image'])
            html = html.replace('{{ hostname }}', container_info['hostname'])
            html = html.replace('{{ node_id }}', node_info['node_id'])
            html = html.replace('{{ node_hostname }}', node_info['node_hostname'])
            html = html.replace('{{ node_role }}', node_info['node_role'])
            html = html.replace('{{ node_name }}', node_info['node_name'])
            html = html.replace('{{ node_labels }}', node_info['node_labels'])
            html = html.replace('{{ node_address }}', node_info['node_address'])
            html = html.replace('{{ app_env }}', env_info['app_env'])
            html = html.replace('{{ cluster_name }}', env_info['cluster_name'])
            html = html.replace('{{ domain }}', env_info['domain'])
            html = html.replace('{{ uptime }}', system_metrics['uptime'])
            html = html.replace('{{ memory_usage }}', system_metrics['memory_usage'])
            html = html.replace('{{ cpu_usage }}', system_metrics['cpu_usage'])
            
            # Cluster information replacements
            cluster_nodes_count = str(len(cluster_info.get('all_nodes', [])))
            cluster_services_count = str(len(cluster_info.get('all_services', [])))
            cluster_stacks_count = str(len(cluster_info.get('all_stacks', [])))
            cluster_networks_count = str(len(cluster_info.get('all_networks', [])))
            cluster_nodes_json = json.dumps(cluster_info.get('all_nodes', []), indent=2)
            cluster_services_json = json.dumps(cluster_info.get('all_services', []), indent=2)
            cluster_stacks_json = json.dumps(cluster_info.get('all_stacks', []), indent=2)
            cluster_networks_json = json.dumps(cluster_info.get('all_networks', []), indent=2)
            
            html = html.replace('{{ cluster_nodes_count }}', cluster_nodes_count)
            html = html.replace('{{ cluster_services_count }}', cluster_services_count)
            html = html.replace('{{ cluster_stacks_count }}', cluster_stacks_count)
            html = html.replace('{{ cluster_networks_count }}', cluster_networks_count)
            html = html.replace('{{ cluster_nodes_json }}', cluster_nodes_json)
            html = html.replace('{{ cluster_services_json }}', cluster_services_json)
            html = html.replace('{{ cluster_stacks_json }}', cluster_stacks_json)
            html = html.replace('{{ cluster_networks_json }}', cluster_networks_json)
            html = html.replace('{{ debug_json }}', esc(json.dumps(debug_data, indent=2)))
            self._send(int(status_code), 'text/html; charset=utf-8', html)
        except Exception:
            self._send(500, 'text/plain; charset=utf-8', 'Error generating error page')

    def _send(self, code, content_type, body):
        data = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    
    def log_message(self, format, *args):
        """Suppress default logging"""
        pass


def main():
    """Main server function"""
    port = int(os.getenv('PORT', '8080'))
    server = HTTPServer(('0.0.0.0', port), ErrorPageHandler)
    print(f'SKStacks Error Pages Server listening on port {port}')
    server.serve_forever()


if __name__ == '__main__':
    main()

