@Library('ssml-global-libs') _

fastapiDeriveJobParams()

// ─── Per-service configuration (the only lines to change for a new service) ──
ENV_SERVICE_NAME = 'py-image-analysis'
ENV_GIT_URL      = 'git@bitbucket.org:ssmlcrm-admin/uzi_image_analysis.git'
ECR_REPO_NAME    = 'uzi-py-image-analysis'

// The FastAPI service is not at the repo root: this repo also carries
// react-image-analysis/, whose console deploys from buildyn-crm.git, not from here.
// PROJECT_DIR moves the docker build context and the Dockerfile path only —
// the ECS deploy still runs at the workspace root.
PROJECT_DIR      = 'py-image-analysis'

fastapiJenkinsBuildPipelineGraviton(ENV_SERVICE_NAME, ENV_GIT_URL, ECR_REPO_NAME, PROJECT_DIR)
