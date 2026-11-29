# Runbook: NSE Index Screener on AWS

Region: **ap-south-1 (Mumbai)**. Replace `indices.example.com` with your subdomain everywhere.

> **STOP: do this before merging this branch to `main`.**
> Render auto-deploys `main`, and the new Dockerfile defaults to `ENV=prod` and does not use Render's `$PORT`,
> so Render builds will start failing the moment this branch lands. First, in the Render dashboard, **suspend the
> service** (Settings -> Suspend Service) or turn **Auto-Deploy off** (Settings -> Build & Deploy). See section 6.

## 0. Find where your domain's DNS lives (2 minutes)
```bash
dig NS example.com +short
```
- `ns-xxx.awsdns-xx.*`: Route 53 (add the record in the Route 53 console).
- `*.ns.cloudflare.com`: Cloudflare (add the record there; set proxy to **DNS only / grey cloud**).
- `*.domaincontrol.com`: GoDaddy; anything else: your registrar's DNS page.

## 1. One-time AWS setup
1. **ECR repository:** ECR -> Create repository -> name `nse-indices` -> private, scan on push ON.
2. **SNS topic (alerts):** SNS -> Topics -> Create -> Standard -> `indices-alerts` -> Create subscription -> Email -> `<admin-email>` -> confirm the email.
3. **Instance role:** IAM -> Roles -> Create -> AWS service -> EC2 -> attach
   `AmazonSSMManagedInstanceCore`, `AmazonEC2ContainerRegistryReadOnly`, `CloudWatchAgentServerPolicy`,
   plus an inline policy:
   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "sns:Publish", "Resource": "<indices-alerts topic ARN>"},
     {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
      "Resource": "arn:aws:logs:ap-south-1:*:log-group:/indices/*"}]}
   ```
   Name it `indices-ec2`.
4. **Security group** `indices-web`: inbound TCP 80 and 443 from `0.0.0.0/0` and `::/0`, UDP 443 from same. **No port 22.**
5. **EC2 instance:** Launch -> Ubuntu Server 24.04 LTS **arm64** -> `t4g.small` -> no key pair -> security group `indices-web` ->
   storage 20 GiB gp3 **encrypted** -> Advanced: IAM instance profile `indices-ec2`, Metadata version **V2 only**,
   Metadata response **hop limit = 2**.
   - Why hop limit 2: it lets the app container reach the instance role (for SNS alerts). The default of 1 makes the
     metadata call from inside Docker fail silently, so alert emails would never be sent.
   - The user data below installs Docker from the official docker.com repo, which gives Engine 25 or newer. The image's
     `HEALTHCHECK --start-interval` needs that; the Ubuntu-packaged `docker.io` is too old.

   User data:
   ```bash
   #!/bin/bash
   set -eux
   apt-get update
   apt-get install -y ca-certificates curl unzip unattended-upgrades
   install -m 0755 -d /etc/apt/keyrings
   curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
   echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
   apt-get update
   apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
   curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip" -o /tmp/awscli.zip
   unzip -q /tmp/awscli.zip -d /tmp && /tmp/aws/install
   dpkg-reconfigure -f noninteractive unattended-upgrades
   mkdir -p /opt/indices/data && chown 10001:10001 /opt/indices/data
   ```
   Tag it `Name=indices-web`.
   **Post-launch check:** wait about 3 minutes, connect with Session Manager (see section 3, step 1) and run
   `docker version` (Server Engine must be **25 or newer**), `docker compose version` and `aws --version`.
   If any is missing, check `/var/log/cloud-init-output.log`.
6. **Elastic IP:** EC2 -> Elastic IPs -> Allocate -> Associate with `indices-web`.
7. **Backups:** EC2 -> Lifecycle Manager -> Create EBS snapshot policy -> target tag `Name=indices-web` volumes ->
   every 24 h at 21:30 UTC (03:00 IST) -> retain 7.
8. **Alarms (CloudWatch -> Alarms -> Create):** `CPUUtilization > 80` for 10 min; `StatusCheckFailed >= 1` for 2 min
   (action: also "Recover this instance"); both notify `indices-alerts`.
   Disk: open a Session Manager shell, download
   `https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/arm64/latest/amazon-cloudwatch-agent.deb`, install it with
   `sudo dpkg -i amazon-cloudwatch-agent.deb`, and start it with this config at `/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json`:
   ```json
   {"metrics": {"append_dimensions": {"InstanceId": "${aws:InstanceId}"},
     "metrics_collected": {"disk": {"measurement": ["used_percent"], "resources": ["/"]}, "mem": {"measurement": ["mem_used_percent"]}}}}
   ```
   `sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json`
   then alarm `CWAgent disk_used_percent > 80` -> `indices-alerts`.
9. **DNS:** add an **A record** `indices` -> the Elastic IP (TTL 300) at the provider found in step 0.

## 2. GitHub -> AWS deploy access (OIDC, no stored keys)
1. IAM -> Identity providers -> Add -> OpenID Connect -> URL `https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`.
2. IAM -> Roles -> Create -> Web identity -> that provider -> audience `sts.amazonaws.com` -> trust policy condition:
   ```json
   "StringLike": {"token.actions.githubusercontent.com:sub": "repo:AjinkyaWagh9/NSE_INDEX_SCREENER:ref:refs/heads/main"}
   ```
   Permissions (inline):
   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
     {"Effect": "Allow", "Action": ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
       "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
      "Resource": "arn:aws:ecr:ap-south-1:<account-id>:repository/nse-indices"},
     {"Effect": "Allow", "Action": "ssm:SendCommand", "Resource": [
       "arn:aws:ec2:ap-south-1:<account-id>:instance/<instance-id>",
       "arn:aws:ssm:ap-south-1::document/AWS-RunShellScript"]},
     {"Effect": "Allow", "Action": "ssm:GetCommandInvocation", "Resource": "*"}]}
   ```
   Name it `indices-github-deploy`.
3. GitHub repo -> Settings -> Secrets and variables -> Actions -> **Variables**:
   `AWS_DEPLOY_ROLE_ARN` = `<role ARN>`, `ECR_REPOSITORY` = `nse-indices`, `EC2_INSTANCE_ID` = `<instance-id>`,
   `PUBLIC_URL` = `https://indices.example.com`.
   The deploy job is skipped until `AWS_DEPLOY_ROLE_ARN` is set. Tests and the image smoke build always run.

## 3. First deploy
1. Connect: EC2 -> instance -> Connect -> **Session Manager**. Then `sudo -i`.
2. Put these four files in `/opt/indices/`: `docker-compose.yml`, `Caddyfile`, `deploy.sh` (all from the repo's `deploy/` folder)
   and `.env`. Paste each with `cat > file <<'EOF' ... EOF`, then `chmod +x /opt/indices/deploy.sh`.
   - `.env` comes from `deploy/env.example`; `chmod 600 /opt/indices/.env`. `deploy.sh` reads `AWS_REGION` from it and
     rewrites `APP_IMAGE=` on each deploy.
   - For `TOKEN_ENC_KEY`, after the first image exists: `docker run --rm <image> python -m web.manage gen-key`.
   - You do **not** need `constraints-web.txt` on the server; it is baked into the image at build time.
   - `deploy.sh` takes a lock (`/opt/indices/.deploy.lock`) so two deploys cannot overlap, and it rolls back to the
     previous image automatically if the new one is not healthy within about 2 minutes. After a successful deploy the
     previous image is saved in `/opt/indices/.previous_image` for manual rollback (section 5).
3. Verify the data directory: `ls -ld /opt/indices/data` must show owner `10001`. The app runs as uid 10001 and must
   own its data dir, otherwise it cannot write its database. (User data already did this; fix with
   `chown 10001:10001 /opt/indices/data` if not.)
4. Kite developer console -> your app -> **Redirect URL** = `https://indices.example.com/admin/kite/callback`.
5. Push to `main` (or re-run the workflow). The deploy job builds, pushes and runs `deploy.sh`.
6. Create the admin: `cd /opt/indices && docker compose exec app python -m web.manage create-admin <name>`.
7. Open `https://indices.example.com/admin`, sign in, click **Connect Zerodha**.

### Expected behaviour during deploys
There is a single server, so a deploy swaps the container in place. Viewers see "Reconnecting..." for roughly
30-60 s and then resume automatically. The admin does **not** need to reconnect Zerodha, because the token is restored
from the database. Deploy outside market hours (09:15-15:30 IST) when possible.

## 4. Daily routine (admin)
Open `/admin` -> sign in -> **Connect Zerodha** -> Zerodha ID, password, TOTP -> back on `/admin` showing "Connected".
If not connected by 09:20 IST on a weekday, an alert email is sent.

## 5. Operations
- **Logs:** CloudWatch -> Log groups -> `/indices/app`, `/indices/caddy`.
- **Restart:** `cd /opt/indices && docker compose restart app` (live feed reconnects from the stored token).
- **Roll back app version:** `/opt/indices/deploy.sh "$(cat /opt/indices/.previous_image)" <registry>`
  (`<registry>` is `<account-id>.dkr.ecr.ap-south-1.amazonaws.com`).
- **Reset an admin password:** `docker compose exec app python -m web.manage reset-password <name>`.
- **Restore data:** stop the stack, create a volume from the latest DLM snapshot, swap it in, start the stack.
- **Rotate TOKEN_ENC_KEY:** change it in `.env`, `docker compose up -d`; the stored token can't be decrypted, so the admin logs in to Zerodha once.
- **Load test before go-live:** see `tools/ws_load.py`.

## 6. Cut-over from Render
**Before merging this branch to `main`:** suspend the Render service or turn off its auto-deploy (see the box at the top).
Render auto-deploys `main`, and the new Dockerfile defaults to `ENV=prod` without Render's `$PORT`, so Render would
start failing.

After AWS is live and verified (the site loads over HTTPS, `/healthz` is OK, the admin has connected Zerodha): delete
the Render service, then remove `render.yaml` and `Procfile` from the repo.
