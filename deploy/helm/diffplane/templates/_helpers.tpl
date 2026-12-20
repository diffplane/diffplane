{{- define "diffplane.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "diffplane.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "diffplane.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "diffplane.labels" -}}
helm.sh/chart: {{ include "diffplane.chart" . }}
{{ include "diffplane.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "diffplane.selectorLabels" -}}
app.kubernetes.io/name: {{ include "diffplane.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "diffplane.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "diffplane.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/* The Secret holding credentials: either one you manage, or one this chart creates. */}}
{{- define "diffplane.secretName" -}}
{{- if .Values.existingSecret }}{{ .Values.existingSecret }}{{ else }}{{ include "diffplane.fullname" . }}-secrets{{ end }}
{{- end }}

{{/*
Pods other than the web tier get their own `name` label. The web Deployment, Service
and PodDisruptionBudget select on the plain selector labels, so a worker or migration
pod carrying them would receive Service traffic and count toward the PDB.
*/}}
{{- define "diffplane.componentSelectorLabels" -}}
app.kubernetes.io/name: {{ include "diffplane.name" .ctx }}-{{ .component }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
{{- end }}

{{/*
Container env, shared by the app, the worker and the migration job so they cannot
drift. Takes the ConfigMap and Secret names because the migration job, a
pre-install hook, runs before the release's own ConfigMap and Secret exist and so
reads hook-scoped copies of them.
*/}}
{{- define "diffplane.envFrom" -}}
envFrom:
  - configMapRef:
      name: {{ .configName }}
  - secretRef:
      name: {{ .secretName }}
{{- if or .ctx.Values.extraEnv .ctx.Values.receptor.enabled }}
env:
{{- if .ctx.Values.receptor.enabled }}
  {{- /* The Receptor controller (templates/receptor.yaml), over mutual TLS. */}}
  - name: RECEPTOR_ADDRESS
    value: "tls://{{ include "diffplane.fullname" .ctx }}-receptor:{{ .ctx.Values.receptor.controlPort }}"
  - name: RECEPTORCTL_CONFIG
    value: /etc/receptorctl/receptorctl.yaml
  - name: RECEPTORCTL_TLSCLIENT
    value: client
  {{- /* Execution nodes accept only signed work; the controller signs it. */}}
  - name: RECEPTOR_SIGN_WORK
    value: "true"
  - name: RECEPTOR_WORK_TLS_CLIENT
    value: mesh
  {{- if .ctx.Values.receptor.secrets.ca }}
  {{- /* The mesh CA, to issue node install bundles (mounted on the web pods only). */}}
  - name: RECEPTOR_CA_DIR
    value: /etc/diffplane/receptor-ca
  {{- end }}
{{- end }}
{{- with .ctx.Values.extraEnv }}
{{ toYaml . | indent 2 }}
{{- end }}
{{- end }}
{{- end }}

{{- define "diffplane.env" -}}
{{ include "diffplane.envFrom" (dict "ctx" . "configName" (printf "%s-config" (include "diffplane.fullname" .)) "secretName" (include "diffplane.secretName" .)) }}
{{- end }}

{{/* Whether the web pods run the deployment worker in-process. */}}
{{- define "diffplane.embeddedWorker" -}}
{{/*
Read the flag without `default`: sprig treats boolean false as empty, so
`false | default "true"` yields "true" and the guard would never fire.
*/}}
{{- $worker := "true" }}
{{- if hasKey .Values.config "RUN_EMBEDDED_WORKER" }}
{{- $worker = .Values.config.RUN_EMBEDDED_WORKER | toString }}
{{- end }}
{{- $worker }}
{{- end }}

{{/*
Guards that fail rendering rather than producing a deployment that misbehaves.
Helm surfaces these at install/upgrade time, before anything reaches the cluster.
*/}}
{{- define "diffplane.validate" -}}
{{- if and (eq (include "diffplane.embeddedWorker" .) "false") (not .Values.worker.enabled) }}
{{- fail "\n\nRUN_EMBEDDED_WORKER=false with worker.enabled=false means no pod will run deployments.\n\nEither leave the embedded worker on, or set worker.enabled=true to run a separate\nworker Deployment (`python -m services.worker`) that consumes the same queue.\n" }}
{{- end }}
{{- if and (not .Values.existingSecret) (not .Values.secrets) }}
{{- fail "\n\nNo secrets configured. Set `existingSecret` to a Secret you manage (preferred), or\npopulate `secrets` and let the chart create one.\n\nSESSION_SECRET and DATABASE_URL are required -- the application will not start\nwithout them.\n" }}
{{- end }}
{{- if and (eq (include "diffplane.environment" .) "production") (hasKey .Values.config "REQUIRE_GOVERNANCE_SIGNATURES") (eq (.Values.config.REQUIRE_GOVERNANCE_SIGNATURES | toString | lower) "false") }}
{{- fail "\n\nREQUIRE_GOVERNANCE_SIGNATURES=false is refused in production: nothing unsigned is ever accepted there.\n" }}
{{- end }}
{{- if eq (.Values.config.POLICY_IMPORT_ENABLED | default "false" | toString | lower) "true" }}
{{- fail "\n\nPOLICY_IMPORT_ENABLED=true lets one admin rewrite the approval and deployment-window\npolicies through the API, effective immediately. Manage policies in version control and\nmount them read-only; see docs/COMPLIANCE_AND_POLICIES.md.\n" }}
{{- end }}
{{- if .Values.receptor.enabled }}
{{- if not (has .Values.receptor.secrets.provider (list "aws" "kubernetes")) }}
{{- fail "\n\nreceptor.secrets.provider must be kubernetes or aws.\n" }}
{{- end }}
{{- if or (not .Values.receptor.secrets.controller) (not .Values.receptor.secrets.client) }}
{{- fail "\n\nreceptor.enabled needs receptor.secrets.controller and receptor.secrets.client\n(scripts/receptor-pki.sh writes them; receptor.secrets.ca is needed to issue node bundles).\n" }}
{{- end }}
{{- if and (not .Values.receptor.peers) (not .Values.receptor.listener.enabled) }}
{{- fail "\n\nreceptor.enabled with no receptor.peers and the listener off: the controller would\nreach no execution node.\n" }}
{{- end }}
{{- if and (eq .Values.receptor.secrets.provider "aws") (not .Values.receptor.secrets.region) }}
{{- fail "\n\nreceptor.secrets.provider=aws needs receptor.secrets.region.\n" }}
{{- end }}
{{- end }}
{{- include "diffplane.validateRunnerEnvironments" . }}
{{- if eq (.Values.config.CORS_ALLOW_ORIGINS | toString) "*" }}
{{- fail "\n\nCORS_ALLOW_ORIGINS must not be \"*\". Wildcard origins cannot be combined with cookie\nauthentication; the application rejects this at startup. List exact origins.\n" }}
{{- end }}
{{- end }}

{{/*
The application image. With image.digest set (the release pipeline sets it to the
digest the diffplane build produced) the reference is pinned: a tag moved or
overwritten later in the registry cannot change what a release runs.
*/}}
{{- define "diffplane.image" -}}
{{- $tag := .Values.image.tag | default .Chart.AppVersion -}}
{{- if .Values.image.digest -}}
{{ .Values.image.repository }}:{{ $tag }}@{{ .Values.image.digest }}
{{- else -}}
{{ .Values.image.repository }}:{{ $tag }}
{{- end -}}
{{- end }}

{{/*
Receptor mesh secrets, one per consumer so each pod reads only its own:
  ca         app pod: issues node install bundles (plugins/ansible_receptor/pki.py)
  client     app pod: receptorctl's client certificate for the controller
  controller controller pod: mesh certificate and the work-signing private key
Keys are the Secret's keys (provider kubernetes) or the JSON keys of the AWS secret
(provider aws); path is the file name in the pod. scripts/receptor-pki.sh
writes these documents.
*/}}
{{- define "diffplane.receptorFileMap" -}}
ca:
  - { key: ca_crt, path: ca.crt }
  - { key: ca_key, path: ca.key }
  - { key: work_public_pem, path: work-public.pem }
client:
  - { key: ca_crt, path: ca.crt }
  - { key: client_crt, path: client.crt }
  - { key: client_key, path: client.key }
controller:
  - { key: ca_crt, path: ca.crt }
  - { key: controller_crt, path: controller.crt }
  - { key: controller_key, path: controller.key }
  - { key: work_private_pem, path: work-private.pem }
{{- end }}

{{/* A pod volume for one receptor secret. Call with (dict "root" $ "purpose" "ca" "name" "vol"). */}}
{{- define "diffplane.receptorVolume" -}}
{{- $root := .root -}}
{{- $files := index (include "diffplane.receptorFileMap" $root | fromYaml) .purpose -}}
- name: {{ .name }}
{{- if eq $root.Values.receptor.secrets.provider "aws" }}
  csi:
    driver: secrets-store.csi.k8s.io
    readOnly: true
    volumeAttributes:
      secretProviderClass: {{ include "diffplane.fullname" $root }}-receptor-{{ .purpose }}
{{- else }}
  secret:
    secretName: {{ index $root.Values.receptor.secrets .purpose }}
    defaultMode: 0440
    items:
    {{- range $files }}
      - { key: {{ .key }}, path: {{ .path }} }
    {{- end }}
{{- end }}
{{- end }}

{{- define "diffplane.receptorServiceAccountName" -}}
{{- .Values.receptor.serviceAccountName | default (include "diffplane.serviceAccountName" .) }}
{{- end }}

{{/*
Receptor client volumes for a pod that submits work (web and worker pods). The mesh CA,
which issues node install bundles, only with "ca" true: the web pods serve that endpoint,
workers never need the CA key.
*/}}
{{- define "diffplane.receptorMounts" -}}
{{- if .root.Values.receptor.enabled }}
- name: receptorctl
  mountPath: /etc/receptorctl/receptorctl.yaml
  subPath: receptorctl.yaml
- name: receptorctl-tls
  mountPath: /etc/receptorctl/tls
  readOnly: true
{{- if and .ca .root.Values.receptor.secrets.ca }}
- name: receptor-ca
  mountPath: /etc/diffplane/receptor-ca
  readOnly: true
{{- end }}
{{- end }}
{{- end }}

{{- define "diffplane.receptorVolumes" -}}
{{- if .root.Values.receptor.enabled }}
- name: receptorctl
  configMap:
    name: {{ include "diffplane.fullname" .root }}-receptor
    items:
      - { key: receptorctl.yaml, path: receptorctl.yaml }
{{ include "diffplane.receptorVolume" (dict "root" .root "purpose" "client" "name" "receptorctl-tls") }}
{{- if and .ca .root.Values.receptor.secrets.ca }}
{{ include "diffplane.receptorVolume" (dict "root" .root "purpose" "ca" "name" "receptor-ca") }}
{{- end }}
{{- end }}
{{- end }}

{{/* "production" when config.DIFFPLANE_ENV is PRODUCTION (any case); otherwise its value, or
"development" -- the application's own rule (core/environment.py). */}}
{{- define "diffplane.environment" -}}
{{- $e := .Values.config.DIFFPLANE_ENV | default "" | toString | trim | lower -}}
{{- if has $e (list "production") }}production{{ else }}{{ $e | default "development" }}{{ end -}}
{{- end }}

{{/*
Governed runners: governedRunner.environments as the JSON list the plugin reads
(GOVERNED_RUNNER_ENVIRONMENTS, plugins/governed_runner/environments.py).
*/}}
{{- define "diffplane.runnerEnvironments" -}}
{{- $out := list -}}
{{- range .Values.governedRunner.environments -}}
{{- $out = append $out (dict
      "name" .name
      "account_id" (toString .accountId)
      "region" .region
      "role_arn" (.roleArn | default "")
      "external_id" (.externalId | default "")
      "deploy_environments" (.deployEnvironments | default list)
      "description" (.description | default "")) -}}
{{- end -}}
{{- toJson $out -}}
{{- end }}

{{/*
The checks the plugin makes again at startup, made at install time so a wrong
list never reaches a running pod.
*/}}
{{- define "diffplane.validateRunnerEnvironments" -}}
{{- if hasKey .Values.config "GOVERNED_RUNNER_ENVIRONMENTS" }}
{{- fail "\n\nSet governed runner environments under governedRunner.environments, not\nconfig.GOVERNED_RUNNER_ENVIRONMENTS.\n" }}
{{- end }}
{{- $seen := dict -}}
{{- range .Values.governedRunner.environments }}
{{- $name := .name | default "" | toString }}
{{- if not (regexMatch "^[a-z0-9][a-z0-9-]{0,31}$" $name) }}
{{- fail (printf "\n\ngovernedRunner.environments: %q is not a name (1-32 lowercase letters, digits, '-').\n" $name) }}
{{- end }}
{{- if hasKey $seen $name }}
{{- fail (printf "\n\ngovernedRunner.environments names %s twice.\n" $name) }}
{{- end }}
{{- $_ := set $seen $name true }}
{{- $account := .accountId | default "" | toString }}
{{- if not (regexMatch "^[0-9]{12}$" $account) }}
{{- fail (printf "\n\ngovernedRunner.environments %s: accountId must be 12 digits in quotes (\"111111111111\"),\nnot %s.\n" $name $account) }}
{{- end }}
{{- if not (regexMatch "^[a-z]{2}(-gov)?-[a-z]+-[0-9]$" (.region | default "" | toString)) }}
{{- fail (printf "\n\ngovernedRunner.environments %s: region must be an AWS region, e.g. eu-central-1.\n" $name) }}
{{- end }}
{{- with .roleArn }}
{{- if not (regexMatch (printf "^arn:aws[a-z-]*:iam::%s:role/" $account) .) }}
{{- fail (printf "\n\ngovernedRunner.environments %s: roleArn must be a role in account %s.\n" $name $account) }}
{{- end }}
{{- end }}
{{- end }}
{{- end }}
