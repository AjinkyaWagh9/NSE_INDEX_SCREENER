# Runbook: NSE Index Screener on AWS

Region: **ap-south-1 (Mumbai)**. Replace `indices.example.com` with your subdomain everywhere.

> **STOP: before pushing `main` to GitHub, delete the OLD Render service.**
> The old service (built from the previous Python setup) auto-deploys `main` from its saved settings. It would build
> the new code with its own start command and no `ENV=prod` (open `/docs`, no origin check, insecure defaults) or fail.
> In the Render dashboard: old service -> Settings -> **Delete Web Service**. To keep testing on Render, create the new
> Docker-based service from `render.yaml` as described in `deploy/RENDER.md`. See section 6.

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
   **Post-launch check:** wait about 3 minutes, connect with Session Manager (see section 3, step 4) and run
   `docker version` (Server Engine must be **25 or newer**), `docker compose version` and `aws --version`.
   If any is missing, check `/var/log/cloud-init-output.log`.
6. **Elastic IP:** EC2 -> Elastic IPs -> Allocate -> Associate with `indices-web`.
7. **Backups:** EC2 -> Lifecycle Manager -> Create EBS snapshot policy -> target resource type **Instance**, target tag `Name=indices-web` ->
   every 24 h at 21:30 UTC (03:00 IST) -> retain 7.
8. **Alarms (CloudWatch -> Alarms -> Create):** `CPUUtilization > 80` for 10 min; `StatusCheckFailed_System >= 1` for 2 min
   (action: "Recover this instance"); `StatusCheckFailed_Instance >= 1` for 3 min (action: "Reboot this instance");
   all notify `indices-alerts`.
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
   {"Version": "2012-10-17", "Statement": [{
     "Effect": "Allow",
     "Principal": {"Federated": "arn:aws:iam::<account-id>:oidc-provider/token.actions.githubusercontent.com"},
     "Action": "sts:AssumeRoleWithWebIdentity",
     "Condition": {
       "StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"},
       "StringLike": {"token.actions.githubusercontent.com:sub": "repo:AjinkyaWagh9/NSE_INDEX_SCREENER:ref:refs/heads/main"}}}]}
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
1. **Create the Kite app:** Kite developer console -> create/open your app -> **Redirect URL** =
   `https://indices.example.com/admin/kite/callback`. Copy the **API key** and **API secret**.
2. **Generate the token encryption key** (on your own computer, no image needed):
   `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   (if `cryptography` is not installed: `openssl rand -base64 32 | tr '+/' '-_'`). It must be 44 characters,
   urlsafe base64. Store it somewhere safe: changing it later forces a Zerodha re-login.
3. **Decide every `.env` value** (names match `deploy/env.example`):

   | Name | Value |
   |---|---|
   | `SITE_HOST` | `indices.example.com` |
   | `PUBLIC_ORIGIN` | `https://indices.example.com` |
   | `AWS_REGION` | `ap-south-1` |
   | `KITE_API_KEY` | from step 1 |
   | `KITE_API_SECRET` | from step 1 |
   | `KITE_ALLOWED_USER_IDS` | your Zerodha client ID, e.g. `AB1234` (comma separated for several) |
   | `TOKEN_ENC_KEY` | from step 2 |
   | `ALERT_SNS_TOPIC_ARN` | the topic ARN from section 1, step 2 |
   | `APP_IMAGE` | leave the placeholder; `deploy.sh` fills it in |
4. **Copy files to the server:** Session Manager (EC2 -> instance -> Connect), then `sudo -i`. Put these four files in
   `/opt/indices/`: `docker-compose.yml`, `Caddyfile`, `deploy.sh` (from the repo's `deploy/` folder) and `.env`
   (from `deploy/env.example` with the values above). Paste each with `cat > file <<'EOF' ... EOF`, then
   `chmod +x /opt/indices/deploy.sh` and `chmod 600 /opt/indices/.env`.
   - You do **not** need `constraints-web.txt` on the server; it is baked into the image at build time.
   - `deploy.sh` reads `AWS_REGION` from `.env`, rewrites `APP_IMAGE=` on each deploy, takes a lock
     (`/opt/indices/.deploy.lock`) so two deploys cannot overlap, and rolls back automatically if the new image is not
     healthy within about 2 minutes. The arm64 image is not smoke-tested in CI (only amd64 is); this health-gated
     rollback is what protects it.
   - After a successful deploy the previous image is saved in `/opt/indices/.previous_image` for manual rollback
     (section 5). Right after the very first deploy it holds only the placeholder, so manual rollback is not possible then.
   - Verify the data directory: `ls -ld /opt/indices/data` must show owner `10001`. The app runs as uid 10001 and must
     own its data dir, otherwise it cannot write its database. (User data already did this; fix with
     `chown 10001:10001 /opt/indices/data` if not.)
5. **Deploy:** push to `main` (or re-run the workflow). The deploy job builds, pushes and runs `deploy.sh`.
6. **Create the admin:** `cd /opt/indices && docker compose exec app python -m web.manage create-admin <name>`.
7. **Sign in and connect:** open `https://indices.example.com/admin`, sign in, click **Connect Zerodha**.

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
- **Roll back app version** (not possible right after the very first deploy): `/opt/indices/deploy.sh "$(cat /opt/indices/.previous_image)" <registry>`
  (`<registry>` is `<account-id>.dkr.ecr.ap-south-1.amazonaws.com`).
- **Reset an admin password:** `docker compose exec app python -m web.manage reset-password <name>`.
- **Admin locked out:** 5 wrong passwords lock that admin for 15 minutes. Wait it out, or run
  `web.manage reset-password <name>` (above), which also clears the lock.
- **Restore data:** stop the stack, create a volume from the latest DLM snapshot, swap it in, start the stack.
- **Rotate TOKEN_ENC_KEY:** change it in `.env`, `docker compose up -d`; the stored token can't be decrypted, so the admin logs in to Zerodha once.
- **Load test before go-live:** run `tools/ws_load.py` against the real host (e.g.
  `python3 tools/ws_load.py --url wss://indices.example.com/ws --origin https://indices.example.com --clients 1000
  --seconds 60`, run during market hours with Zerodha connected, from the server or a clock-synced machine) and check it prints PASS.

## 6. Render (testing) and cut-over
**Before pushing `main`: delete the old Render service** (see the box at the top). It auto-deploys `main` from its
saved settings, not from `render.yaml`, so it would serve the new code publicly in dev mode, or fail to start.

To keep a Render test copy, create a new service from `render.yaml` (Docker, prod mode, free plan) by following
`deploy/RENDER.md`. A Kite app has one Redirect URL: point it at whichever host you are using
(`https://<host>/admin/kite/callback`).

After AWS is live and verified (the site loads over HTTPS, `/healthz` is OK, the admin has connected Zerodha):
set the Kite Redirect URL to the AWS subdomain and delete the Render test service (or keep it as a fallback).
