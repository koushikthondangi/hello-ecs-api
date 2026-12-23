# Hello ECS API: PowerShell → GitHub → ECR → ECS Fargate

This is a small FastAPI service with automated tests and a GitHub Actions deployment. A push to `main` runs tests, builds a Docker image, pushes a commit-tagged image to Amazon ECR, and updates an Amazon ECS Fargate service. GitHub authenticates to AWS with OIDC, so no long-lived AWS key is stored in GitHub.

## What you will create

`/` and `/health` API endpoints → Docker image → private ECR repository → ECS Fargate service → public Application Load Balancer (ALB). The ALB makes the API reachable over HTTP. ECS sends container logs to CloudWatch Logs. This tutorial uses one task and public subnets behind the ALB to keep the first deployment understandable. AWS charges for resources such as the ALB and running Fargate task; delete the stack when finished.

## 1. Install tools on Windows

Open PowerShell. Install Git, Docker Desktop, and Python 3.12 or newer from their official sites if you do not already have them. Start Docker Desktop and wait until it says the engine is running. Install AWS CLI v2 (official PowerShell installer):

```powershell
irm https://awscli.amazonaws.com/v2/install.ps1 | iex
aws --version
git --version
docker --version
python --version
```

You need an AWS account and permission to create ECR, ECS, IAM, VPC, EC2 security groups, Elastic Load Balancing, and CloudWatch resources. Use an IAM Identity Center/role profile if your organization provides one. Otherwise configure an IAM user intended for development (never use root credentials):

```powershell
aws configure --profile dev
$env:AWS_PROFILE = 'dev'
aws sts get-caller-identity
```

At the prompts, enter the access key credentials, default region (for example `us-east-1`), and `json`. Keep credentials out of source files and GitHub. Choose one region and use it consistently. Set convenient variables for this walkthrough:

```powershell
$Region = 'us-east-1'       # replace if needed
$Repo = 'hello-ecs-api'
$Cluster = 'hello-ecs-cluster'
$Service = 'hello-ecs-api'
$AccountId = aws sts get-caller-identity --query Account --output text
$Registry = "$AccountId.dkr.ecr.$Region.amazonaws.com"
```

## 2. Run and test the API locally

In PowerShell, change to the folder containing this README. If you cloned it, use that clone's path:

```powershell
Set-Location 'C:\path\to\build-and-test-an-api-push'
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
python -m pytest -q
uvicorn app.main:app --reload --port 8000
```

Keep that terminal open. In a second PowerShell window, check both endpoints:

```powershell
Invoke-RestMethod http://localhost:8000/
Invoke-RestMethod http://localhost:8000/health
```

Stop the server with `Ctrl+C`. The first response should include `Hello from ECS Fargate!`; the health response should say `healthy`.

## 3. Create a GitHub repository and push the project

Create an empty repository on GitHub named `hello-ecs-api` (do not add a README, license, or `.gitignore`, since this folder already has files). Then in PowerShell:

```powershell
git init
git add .
git commit -m "Create hello ECS API"
git branch -M main
git remote add origin https://github.com/YOUR_GITHUB_NAME/hello-ecs-api.git
git push -u origin main
```

Replace `YOUR_GITHUB_NAME`. GitHub may prompt you to sign in through a browser. Do not put a password or token in the remote URL.

## 4. Create the ECR repository

Create a private repository with immutable image tags. Run:

```powershell
aws ecr create-repository --repository-name $Repo --image-tag-mutability IMMUTABLE --image-scanning-configuration scanOnPush=true --region $Region
```

If it says the repository already exists, continue. Authenticate Docker, build, and push an initial image. The initial image gives ECS something to launch before GitHub Actions takes over:

```powershell
aws ecr get-login-password --region $Region | docker login --username AWS --password-stdin $Registry
docker build -t "${Repo}:initial" .
docker tag "${Repo}:initial" "${Registry}/${Repo}:initial"
docker push "${Registry}/${Repo}:initial"
```

ECR login tokens expire; repeat the login command if a later push says authorization failed.

## 5. Create the ECS service in the AWS Console

This console path creates a starter network, cluster, task definition, and load-balanced service. Console labels can shift slightly over time.

1. In the AWS Console, confirm the region selector matches `$Region`. Open **Elastic Container Service (ECS)** → **Clusters** → **Create cluster**. Name it `hello-ecs-cluster`, choose AWS Fargate/serverless infrastructure, and create it.
2. Open **Task definitions** → **Create new task definition**. Choose **Fargate**. Set family to `hello-ecs-api`, operating system Linux, CPU `0.25 vCPU`, memory `0.5 GB`, and task execution role `ecsTaskExecutionRole`. If the role is missing, use the console option to create the task execution role. ECS needs this role to pull the ECR image and write logs; it is separate from permissions your application code might need.
3. Add a container named `api`, image URI `$Registry/hello-ecs-api:initial`, and container port `8000` using TCP. Leave essential enabled. Enable **CloudWatch Logs** for the container and keep the generated log group/stream settings. Create the task definition. The task execution role must have `AmazonECSTaskExecutionRolePolicy` attached so ECS can pull from ECR and write those logs.
4. Open your cluster → **Create** → **Create service**. Choose launch type/capacity provider **Fargate**, family `hello-ecs-api` and revision 1, service name `hello-ecs-api`, desired tasks `1`, and deployment type rolling update.
5. For networking, use the default VPC and at least two public subnets in different Availability Zones. Turn on **Assign public IP** for tasks if the wizard asks; this starter setup lets tasks pull ECR images and send logs without a NAT gateway. For production, use private subnets with NAT or VPC endpoints instead.
6. Create or select a task security group that allows inbound TCP `8000` **from the load balancer security group only**. Do not allow port 8000 from `0.0.0.0/0` when using the ALB.
7. Enable an Application Load Balancer, internet-facing, with an HTTP listener on port 80. Create a target group that forwards to container `api:8000`, target type **IP**, and health check path `/health`. Allow inbound HTTP port 80 from the internet to the ALB security group. Create the service.
8. Wait until the service has one running task and the target is healthy. On the cluster/service page, open the load balancer DNS name in a browser and add `/health`. The result should be `{"status":"healthy"}`. Also try the root URL.

If a task stops, open **ECS → cluster → service → Tasks**, select the stopped task, and read **Stopped reason**. Then inspect **CloudWatch → Log groups** for the service log stream. Typical causes are a wrong image URI, missing task execution role, or security group/port mismatch.

## 6. Let GitHub Actions deploy on each push

The workflow at `.github/workflows/deploy.yml` tests, builds and pushes a new immutable image tagged with the Git commit SHA, registers a task definition revision with that image, and waits for the service to become stable. Configure GitHub-to-AWS OIDC before expecting the workflow to pass.

### 6a. Add the GitHub OIDC provider in AWS

In **IAM → Identity providers**, add provider URL `https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`. If it already exists, reuse it. OIDC avoids putting an AWS access key in repository secrets.

### 6b. Create a narrowly scoped deploy role

In **IAM → Roles → Create role**, select **Web identity**, choose the GitHub provider and audience `sts.amazonaws.com`. Restrict the subject to your exact repository and `main` branch:

```text
repo:YOUR_GITHUB_NAME/hello-ecs-api:ref:refs/heads/main
```

Name the role `GitHubHelloEcsApiDeploy`. In its trust relationship, verify these conditions are present (replace the repository owner/name):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::YOUR_ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:YOUR_GITHUB_NAME/hello-ecs-api:ref:refs/heads/main"
      }
    }
  }]
}
```

Attach permissions for only this repository and service. For a beginner walkthrough, create an inline policy using the JSON below, replacing account ID, region, and names. This grants ECR upload actions to one repository and ECS task-definition/service update actions. The `iam:PassRole` resources are required because the workflow registers task definitions that refer to the pre-created ECS task execution role. They should name the execution role used in step 5; do not use `*` for PassRole.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect":"Allow","Action":["ecr:GetAuthorizationToken"],"Resource":"*"},
    {"Effect":"Allow","Action":["ecr:BatchCheckLayerAvailability","ecr:InitiateLayerUpload","ecr:UploadLayerPart","ecr:CompleteLayerUpload","ecr:PutImage"],"Resource":"arn:aws:ecr:REGION:ACCOUNT_ID:repository/hello-ecs-api"},
    {"Effect":"Allow","Action":["ecs:DescribeTaskDefinition","ecs:RegisterTaskDefinition","ecs:UpdateService","ecs:DescribeServices"],"Resource":"*"},
    {"Effect":"Allow","Action":"iam:PassRole","Resource":"arn:aws:iam::ACCOUNT_ID:role/ecsTaskExecutionRole","Condition":{"StringLike":{"iam:PassedToService":"ecs-tasks.amazonaws.com"}}}
  ]
}
```

If the task definition uses a differently named execution role, put its exact role ARN in `iam:PassRole`. ECS APIs used here may require resource `*` for some operations; tighten this policy further for a production account. Do not attach `AdministratorAccess` to the GitHub role.

### 6c. Set GitHub repository variables and secret

On GitHub, open your repository → **Settings → Secrets and variables → Actions**.

- Under **Variables**, add `AWS_REGION` (`us-east-1` or your chosen region), `ECR_REPOSITORY` (`hello-ecs-api`), `ECS_CLUSTER` (`hello-ecs-cluster`), and `ECS_SERVICE` (`hello-ecs-api`).
- Under **Secrets**, add `AWS_ROLE_TO_ASSUME` with the role ARN, for example `arn:aws:iam::123456789012:role/GitHubHelloEcsApiDeploy`.

No AWS access key is needed. In IAM, the role's trust subject and the GitHub repository/branch must match exactly.

## 7. Deploy and verify

Make a small change, then push it from PowerShell:

```powershell
git add .
git commit -m "Trigger automated deployment"
git push
```

On GitHub, open **Actions** and select **Test, build, push, deploy**. Each step should pass, including `python -m pytest`, ECR push, and ECS stability wait. Afterward, refresh the ALB `/health` URL. In ECR, you should see an image tag matching the commit SHA. ECS should show a new task definition revision and one running task.

If the workflow fails, read the first failed step. `Not authorized to perform sts:AssumeRoleWithWebIdentity` usually means the role trust subject/provider is wrong. ECR `AccessDenied` means the inline permissions/repository ARN do not match. `iam:PassRole` errors mean the execution role ARN is wrong or missing. If deployment waits and times out, inspect ECS stopped-task reason and CloudWatch logs.

## 8. Clean up to stop ongoing charges

Delete the ECS service first (ECS → cluster → service → Update desired count to 0, then delete the service), then delete the cluster if empty. Delete the ALB and target group in **EC2 → Load Balancers / Target Groups** if the console-created resources remain. Delete the ECR repository and its images only if you no longer need them:

```powershell
aws ecr delete-repository --repository-name $Repo --force --region $Region
```

Also remove the IAM deploy role and GitHub OIDC provider only if they are dedicated to this demo and not shared by other workflows. Check CloudWatch log groups and delete the demo's group if desired. Confirm in Billing that resources are gone.

## Files in this starter

- `app/main.py`: API routes
- `tests/test_api.py`: automated endpoint tests
- `Dockerfile`: production container image
- `.github/workflows/deploy.yml`: test, image push, and ECS deployment pipeline
