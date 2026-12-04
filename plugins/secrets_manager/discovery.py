"""
Secret Discovery Module

Scans Helm charts, Terraform code, and other IaC for secret references.
"""
import re
import yaml
import logging
from typing import List, Dict, Any, Optional, Set
from pathlib import Path

logger = logging.getLogger(__name__)


class SecretReference:
    """Represents a discovered secret reference"""
    
    def __init__(
        self,
        secret_type: str,  # vault, aws, azure, gcp, k8s
        secret_path: str,
        key: Optional[str] = None,
        source_file: Optional[str] = None,
        line_number: Optional[int] = None,
        context: Optional[str] = None
    ):
        self.secret_type = secret_type
        self.secret_path = secret_path
        self.key = key
        self.source_file = source_file
        self.line_number = line_number
        self.context = context
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "secret_type": self.secret_type,
            "secret_path": self.secret_path,
            "key": self.key,
            "source_file": self.source_file,
            "line_number": self.line_number,
            "context": self.context
        }


class HelmSecretDiscovery:
    """Discovers secrets in Helm charts"""
    
    # Patterns for different secret types
    PATTERNS = {
        "vault": [
            r'vault:([^\s\'"]+)',  # vault:secret/path
            r'path:\s*["\']?([^"\'\s]+)["\']?.*vault',  # YAML vault annotation
        ],
        "aws": [
            # The whole ARN, not the part after `secret:`. That part is the name plus
            # a random six-character suffix AWS appends, which is neither the name nor
            # a usable SecretId; the full ARN is, and matches what the YAML scan stores.
            r'(arn:aws:secretsmanager:[^:]+:[^:]+:secret:[^\s\'"]+)',
            r'secretsmanager\.([a-zA-Z0-9/_+=.@-]+)',
        ],
        "azure": [
            r'@Microsoft\.KeyVault\(SecretUri=([^\)]+)\)',
            r'vaultName:\s*["\']?([^"\'\s]+)["\']?',
        ],
        "gcp": [
            r'projects/([^/]+)/secrets/([^/]+)',
            r'secret-manager://([^\s\'"]+)',
        ]
    }
    
    def discover_from_helm_chart(self, chart_path: str) -> List[SecretReference]:
        """Scan Helm chart directory for secret references"""
        secrets = []
        chart_dir = Path(chart_path)
        
        if not chart_dir.exists():
            logger.warning(f"Chart path does not exist: {chart_path}")
            return secrets
        
        # Scan values files
        for values_file in chart_dir.glob("**/values*.yaml"):
            secrets.extend(self._scan_yaml_file(values_file))
        
        # Scan template files
        templates_dir = chart_dir / "templates"
        if templates_dir.exists():
            for template_file in templates_dir.glob("**/*.yaml"):
                secrets.extend(self._scan_yaml_file(template_file))
        
        return secrets
    
    def discover_from_yaml_content(self, content: str, source_file: str = "content") -> List[SecretReference]:
        """Scan YAML content for secret references"""
        secrets = []
        
        try:
            # Parse YAML
            docs = yaml.safe_load_all(content)
            for doc in docs:
                if doc:
                    secrets.extend(self._scan_yaml_object(doc, source_file))
        except yaml.YAMLError as e:
            logger.error(f"Failed to parse YAML: {e}")
        
        # Also scan raw text for patterns
        secrets.extend(self._scan_text_patterns(content, source_file))
        
        return secrets
    
    def _scan_yaml_file(self, file_path: Path) -> List[SecretReference]:
        """Scan a YAML file for secrets"""
        try:
            with open(file_path, 'r') as f:
                content = f.read()
            return self.discover_from_yaml_content(content, str(file_path))
        except Exception as e:
            logger.error(f"Failed to scan {file_path}: {e}")
            return []
    
    def _scan_yaml_object(self, obj: Any, source_file: str, path: str = "") -> List[SecretReference]:
        """Recursively scan YAML object for secret references"""
        secrets = []
        
        if isinstance(obj, dict):
            for key, value in obj.items():
                current_path = f"{path}.{key}" if path else key
                
                # Check for vault annotations
                if key == "vault" and isinstance(value, str):
                    secrets.append(SecretReference(
                        secret_type="vault",
                        secret_path=value,
                        source_file=source_file,
                        context=current_path
                    ))
                
                # Check for AWS secrets
                elif key in ["secretName", "secret"] and isinstance(value, str):
                    if "arn:aws:secretsmanager" in value:
                        secrets.append(SecretReference(
                            secret_type="aws",
                            secret_path=value,
                            source_file=source_file,
                            context=current_path
                        ))
                
                # Check for Azure Key Vault
                elif key == "keyVault" or "keyvault" in key.lower():
                    if isinstance(value, dict):
                        vault_name = value.get("name") or value.get("vaultName")
                        secret_name = value.get("secretName")
                        if vault_name and secret_name:
                            secrets.append(SecretReference(
                                secret_type="azure",
                                secret_path=f"{vault_name}/{secret_name}",
                                source_file=source_file,
                                context=current_path
                            ))
                
                # Recurse
                secrets.extend(self._scan_yaml_object(value, source_file, current_path))
        
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                secrets.extend(self._scan_yaml_object(item, source_file, f"{path}[{idx}]"))
        
        elif isinstance(obj, str):
            # Check string values for secret patterns
            for secret_type, patterns in self.PATTERNS.items():
                for pattern in patterns:
                    matches = re.finditer(pattern, obj)
                    for match in matches:
                        secrets.append(SecretReference(
                            secret_type=secret_type,
                            secret_path=match.group(1) if match.groups() else match.group(0),
                            source_file=source_file,
                            context=path
                        ))
        
        return secrets
    
    def _scan_text_patterns(self, content: str, source_file: str) -> List[SecretReference]:
        """Scan text for secret patterns"""
        secrets = []
        lines = content.split('\n')
        
        for line_num, line in enumerate(lines, 1):
            for secret_type, patterns in self.PATTERNS.items():
                for pattern in patterns:
                    matches = re.finditer(pattern, line)
                    for match in matches:
                        secrets.append(SecretReference(
                            secret_type=secret_type,
                            secret_path=match.group(1) if match.groups() else match.group(0),
                            source_file=source_file,
                            line_number=line_num,
                            context=line.strip()
                        ))
        
        return secrets


class TerraformSecretDiscovery:
    """Discovers secrets in Terraform code"""
    
    PATTERNS = {
        "vault": [
            r'(?:data|resource)\s+"vault_generic_secret"\s+"[^"]+"\s+\{\s+path\s+=\s+"([^"]+)"',
            r'vault_generic_secret\.([^\s.]+)',
        ],
        "aws": [
            r'(?:data|resource)\s+"aws_secretsmanager_secret"\s+"[^"]+"\s+\{\s+name\s+=\s+"([^"]+)"',
            r'(?:data|resource)\s+"aws_secretsmanager_secret"\s+"[^"]+"\s+\{\s+arn\s+=\s+"([^"]+)"',
            r'aws_secretsmanager_secret\.([^\s.]+)',
        ],
        "azure": [
            r'(?:data|resource)\s+"azurerm_key_vault_secret"\s+"[^"]+"\s+\{\s+name\s+=\s+"([^"]+)"',
            r'azurerm_key_vault_secret\.([^\s.]+)',
        ],
        "gcp": [
            r'(?:data|resource)\s+"google_secret_manager_secret"\s+"[^"]+"\s+\{\s+secret_id\s+=\s+"([^"]+)"',
            r'google_secret_manager_secret\.([^\s.]+)',
        ]
    }
    
    def discover_from_terraform_dir(self, terraform_path: str) -> List[SecretReference]:
        """Scan Terraform directory for secret references"""
        secrets = []
        tf_dir = Path(terraform_path)
        
        if not tf_dir.exists():
            logger.warning(f"Terraform path does not exist: {terraform_path}")
            return secrets
        
        # Scan .tf files
        for tf_file in tf_dir.glob("**/*.tf"):
            secrets.extend(self._scan_terraform_file(tf_file))
        
        return secrets
    
    def discover_from_terraform_content(self, content: str, source_file: str = "content") -> List[SecretReference]:
        """Scan Terraform content for secret references.

        Matching runs over the whole document, not line by line. Every data-source
        pattern in PATTERNS spans two lines -- `data "vault_generic_secret" "x" {`
        followed by `path = "..."` -- so a per-line scan could never match them. Only
        the single-line reference forms (`vault_generic_secret.name`) ever hit, which
        meant a standard Terraform block like

            data "vault_generic_secret" "database" {
              path = "secret/data/database/credentials"
            }

        was silently discovered as nothing at all.

        Duplicates are suppressed because the block form and the reference form can
        both match the same declaration.
        """
        secrets = []
        seen = set()

        for secret_type, patterns in self.PATTERNS.items():
            for pattern in patterns:
                for match in re.finditer(pattern, content, re.MULTILINE):
                    secret_path = match.group(1) if match.groups() else match.group(0)
                    key = (secret_type, secret_path)
                    if key in seen:
                        continue
                    seen.add(key)

                    # Derive the line number from the match offset so it still points
                    # at the declaration.
                    line_num = content.count('\n', 0, match.start()) + 1
                    context = content.splitlines()[line_num - 1].strip() if content else ""

                    secrets.append(SecretReference(
                        secret_type=secret_type,
                        secret_path=secret_path,
                        source_file=source_file,
                        line_number=line_num,
                        context=context
                    ))

        return secrets
    
    def _scan_terraform_file(self, file_path: Path) -> List[SecretReference]:
        """Scan a Terraform file for secrets"""
        try:
            with open(file_path, 'r') as f:
                content = f.read()
            return self.discover_from_terraform_content(content, str(file_path))
        except Exception as e:
            logger.error(f"Failed to scan {file_path}: {e}")
            return []


class SecretDiscoveryEngine:
    """Main secret discovery engine"""
    
    def __init__(self):
        self.helm_discovery = HelmSecretDiscovery()
        self.terraform_discovery = TerraformSecretDiscovery()
    
    def discover_from_helm(self, chart_path: str) -> List[SecretReference]:
        """Discover secrets from Helm chart"""
        return self.helm_discovery.discover_from_helm_chart(chart_path)
    
    def discover_from_terraform(self, terraform_path: str) -> List[SecretReference]:
        """Discover secrets from Terraform code"""
        return self.terraform_discovery.discover_from_terraform_dir(terraform_path)
    
    def discover_from_yaml(self, content: str, source: str = "yaml") -> List[SecretReference]:
        """Discover secrets from YAML content"""
        return self.helm_discovery.discover_from_yaml_content(content, source)
    
    def discover_from_terraform_code(self, content: str, source: str = "terraform") -> List[SecretReference]:
        """Discover secrets from Terraform content"""
        return self.terraform_discovery.discover_from_terraform_content(content, source)
    
    def deduplicate_secrets(self, secrets: List[SecretReference]) -> List[SecretReference]:
        """Remove duplicate secret references"""
        seen = set()
        unique_secrets = []
        
        for secret in secrets:
            key = (secret.secret_type, secret.secret_path, secret.key)
            if key not in seen:
                seen.add(key)
                unique_secrets.append(secret)
        
        return unique_secrets
