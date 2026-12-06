import http.server
import json

applications = {
    "test-app": {
        "metadata": {"name": "test-app", "namespace": "default"},
        "spec": {
            "project": "default",
            "source": {"repoURL": "https://github.com/example/repo", "path": "k8s"},
            "destination": {"server": "https://kubernetes.default.svc", "namespace": "default"}
        },
        "status": {
            "health": {"status": "Healthy"},
            "sync": {"status": "Synced"}
        }
    }
}

class ArgoCDHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/healthz':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
        elif self.path == '/api/v1/applications':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"items": list(applications.values())}).encode())
        elif self.path.startswith('/api/v1/applications/'):
            name = self.path.split('/')[-1]
            if name in applications:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(applications[name]).encode())
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == '/api/v1/session':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"token": "mock-argocd-token"}).encode())
        elif self.path == '/api/v1/applications':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            app_data = json.loads(post_data.decode())
            name = app_data.get('metadata', {}).get('name', 'new-app')
            applications[name] = {
                "metadata": {"name": name, "namespace": app_data.get('metadata', {}).get('namespace', 'default')},
                "spec": app_data.get('spec', {}),
                "status": {"health": {"status": "Healthy"}, "sync": {"status": "Synced"}}
            }
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(applications[name]).encode())
        elif self.path.endswith('/sync'):
            name = self.path.split('/')[-2]
            if name in applications:
                applications[name]["status"]["sync"]["status"] = "Synced"
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(applications[name]).encode())
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

def run(port=8080):
    server_address = ('', port)
    httpd = http.server.HTTPServer(server_address, ArgoCDHandler)
    print(f"Starting mock ArgoCD server on port {port}...")
    httpd.serve_forever()

if __name__ == '__main__':
    run()
