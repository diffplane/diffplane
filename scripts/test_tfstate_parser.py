#!/usr/bin/env python3
import json
import urllib.request
import urllib.parse
import http.cookiejar
import sys

BASE_URL = "http://localhost:8080"

# Setup cookie jar to preserve session
cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
urllib.request.install_opener(opener)

def login():
    print("Logging in as admin...")
    login_data = urllib.parse.urlencode({
        "username": "admin",
        "password": "adminpass"
    }).encode("utf-8")
    
    req = urllib.request.Request(f"{BASE_URL}/login", data=login_data)
    try:
        with urllib.request.urlopen(req) as res:
            if res.status == 200:
                print("✓ Logged in successfully!")
                return True
    except Exception as e:
        print(f"❌ Login failed: {e}")
        return False

def ingest_state(workspace, serial, resources):
    print(f"Ingesting state for {workspace} (Serial: #{serial})...")
    tfstate = {
        "format_version": "1.0",
        "terraform_version": "1.8.0",
        "serial": serial,
        "lineage": "f3b392ac-7945-4df3-a178-9e6e3c98dc1c",
        "resources": resources
    }
    
    payload = json.dumps({
        "workspace": workspace,
        "state_data": tfstate
    }).encode("utf-8")
    
    req = urllib.request.Request(
        f"{BASE_URL}/api/plugins/tfstate_parser/ingest",
        data=payload,
        headers={"Content-Type": "application/json"}
    )
    
    try:
        with urllib.request.urlopen(req) as res:
            if res.status in (200, 201):
                data = json.loads(res.read().decode())
                print(f"✓ Ingested state ID: {data['id']}")
                return data['id']
    except Exception as e:
        print(f"❌ Ingestion failed: {e}")
        return None

def list_states():
    print("Listing ingested states...")
    req = urllib.request.Request(f"{BASE_URL}/api/plugins/tfstate_parser/states")
    try:
        with urllib.request.urlopen(req) as res:
            states = json.loads(res.read().decode())
            print(f"✓ Found {len(states)} states:")
            for s in states:
                print(f"  - ID: {s['id']} | Workspace: {s['workspace']} | Serial: #{s['serial']} | Created: {s['created_at']}")
            return states
    except Exception as e:
        print(f"❌ Listing states failed: {e}")
        return []

def compare_states(state_id_a, state_id_b):
    print(f"Comparing State {state_id_a} and State {state_id_b}...")
    req = urllib.request.Request(f"{BASE_URL}/api/plugins/tfstate_parser/compare?state_id_a={state_id_a}&state_id_b={state_id_b}")
    try:
        with urllib.request.urlopen(req) as res:
            comparison = json.loads(res.read().decode())
            print("✓ Comparison results:")
            comp = comparison["comparison"]
            print(f"  Added: {comp['added_count']}")
            for item in comp['added']:
                print(f"    + {item['address']} ({item['type']})")
            print(f"  Modified: {comp['modified_count']}")
            for item in comp['modified']:
                print(f"    ~ {item['address']} ({item['type']}) changes:")
                for k, v in item['changes'].items():
                    print(f"        {k}: {v['old']} -> {v['new']}")
            print(f"  Removed: {comp['removed_count']}")
            for item in comp['removed']:
                print(f"    - {item['address']} ({item['type']})")
            return comparison
    except Exception as e:
        print(f"❌ Comparison failed: {e}")
        return None

if __name__ == "__main__":
    if not login():
        sys.exit(1)
        
    # State 1: 2 resources
    resources_1 = [
        {
            "mode": "managed",
            "type": "aws_instance",
            "name": "web",
            "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
            "instances": [
                {
                    "index_key": 0,
                    "attributes": {
                        "ami": "ami-123456",
                        "instance_type": "t2.micro",
                        "tags": {"Name": "web-server-0"}
                    }
                }
            ]
        },
        {
            "mode": "managed",
            "type": "aws_security_group",
            "name": "allow_http",
            "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
            "instances": [
                {
                    "attributes": {
                        "name": "allow_http",
                        "ingress": [{"port": 80, "protocol": "tcp"}]
                    }
                }
            ]
        }
    ]
    
    # State 2: 1 modified resource, 1 added resource
    resources_2 = [
        {
            "mode": "managed",
            "type": "aws_instance",
            "name": "web",
            "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
            "instances": [
                {
                    "index_key": 0,
                    "attributes": {
                        "ami": "ami-123456",
                        "instance_type": "t2.medium",  # Modified
                        "tags": {"Name": "web-server-0"}
                    }
                }
            ]
        },
        {
            "mode": "managed",
            "type": "aws_security_group",
            "name": "allow_http",
            "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
            "instances": [
                {
                    "attributes": {
                        "name": "allow_http",
                        "ingress": [{"port": 80, "protocol": "tcp"}]
                    }
                }
            ]
        },
        {
            "mode": "managed",
            "type": "aws_instance",
            "name": "db",  # Added
            "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
            "instances": [
                {
                    "attributes": {
                        "ami": "ami-789012",
                        "instance_type": "t2.large",
                        "tags": {"Name": "db-server"}
                    }
                }
            ]
        }
    ]
    
    id1 = ingest_state("staging", 1, resources_1)
    id2 = ingest_state("staging", 2, resources_2)
    
    if id1 and id2:
        list_states()
        compare_states(id1, id2)
    else:
        print("❌ Ingestion tests failed, skipping list/compare tests")
