# Demo-only client secrets matching apps/*/clients.json. Usage: source iga_tool/scripts/demo_env.sh
# In a real deployment these come from a secret store (e.g. a Kubernetes Secret), never the repo.
export IGA_HR_CLIENT_SECRET="demo-hr-secret"
export IGA_SAAS_CLIENT_SECRET="demo-saas-secret"
