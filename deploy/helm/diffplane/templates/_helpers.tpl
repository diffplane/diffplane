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
{{- with .ctx.Values.extraEnv }}
env:
{{ toYaml . | indent 2 }}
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
{{- if eq (.Values.config.DIFFPLANE_ALLOW_INSECURE_DEV_DEFAULTS | default "false" | toString | lower) "true" }}
{{- fail "\n\nDIFFPLANE_ALLOW_INSECURE_DEV_DEFAULTS=true lets the application start with published\ndevelopment secrets and demo passwords. It is for docker-compose on a laptop only.\n" }}
{{- end }}
{{- if eq (.Values.config.POLICY_IMPORT_ENABLED | default "false" | toString | lower) "true" }}
{{- fail "\n\nPOLICY_IMPORT_ENABLED=true lets one admin rewrite the approval and deployment-window\npolicies through the API, effective immediately. Manage policies in version control and\nmount them read-only; see docs/COMPLIANCE_AND_POLICIES.md.\n" }}
{{- end }}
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
