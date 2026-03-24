# Adding a New Application to AppStream

Use this guide whenever a new application needs to be added to the WorkSpaces Applications fleet
(e.g. YourApp1 Client, YourApp2 Client, YourApp3 Client, or any other tool).

---

## How It Works

AppStream uses a **custom image** that has all apps pre-installed.
To add a new app you create an Image Builder from the existing image, install the app,
create a new image, then update the fleet to use it.

```
Existing Image (your-project-image)
    │
    ▼
Image Builder  ← you connect here and install the new app
    │
    ▼
New Image (your-project-image-v2)
    │
    ▼
Fleet updated → all new sessions get the new app
```

---

## Step-by-Step

### Step 1 — Create Image Builder from Existing Image

```bash
aws appstream create-image-builder \
  --name your-project-image-builder-v2 \
  --image-name your-project-image \
  --instance-type stream.standard.large \
  --no-enable-default-internet-access \
  --vpc-config SubnetIds=subnet-xxxxxxxxxxxx,SecurityGroupIds=<your-project-appstream-fleet-sg-id> \
  --profile YourSSOProfile --region us-west-2
```

> Get the SG ID:
> ```bash
> aws ec2 describe-security-groups \
>   --filters Name=group-name,Values=your-project-appstream-fleet-sg Name=vpc-id,Values=vpc-xxxxxxxxxxxx \
>   --query 'SecurityGroups[0].GroupId' --output text \
>   --profile YourSSOProfile --region us-west-2
> ```

### Step 2 — Wait for Image Builder to be RUNNING (~10-15 min)

```bash
aws appstream describe-image-builders \
  --names your-project-image-builder-v2 \
  --query 'ImageBuilders[0].State' --output text \
  --profile YourSSOProfile --region us-west-2
```

Wait until output shows `RUNNING`.

### Step 3 — Connect and Install the Application

1. Open AWS Console → AppStream 2.0 → Image Builders
2. Select `your-project-image-builder-v2` → click **Connect**
3. Windows desktop opens in your browser
4. Install the application:
   - Download installer (from internal S3, network share, or vendor URL)
   - Run installer as Administrator
   - Complete installation and verify app launches correctly
5. Pin app to taskbar (optional — improves customer experience)

### Step 4 — Create New Image via Image Assistant

1. On the Image Builder desktop — open **Image Assistant** (desktop shortcut or Start menu)
2. Click **Add App** → browse to the application executable
3. Set display name (what customers see)
4. Click **Next** through the wizard
5. On the final screen — set image name: `your-project-image-v2` (increment version each time)
6. Click **Disconnect and Create Image**
7. Image Builder stops automatically

### Step 5 — Wait for Image to be AVAILABLE (~15-20 min)

```bash
aws appstream describe-images \
  --names your-project-image-v2 \
  --query 'Images[0].State' --output text \
  --profile YourSSOProfile --region us-west-2
```

Wait until output shows `AVAILABLE`.

### Step 6 — Update Fleet to Use New Image

```bash
# Stop fleet first
aws appstream stop-fleet \
  --name your-project-fleet \
  --profile YourSSOProfile --region us-west-2

# Wait for STOPPED state
aws appstream describe-fleets \
  --names your-project-fleet \
  --query 'Fleets[0].State' --output text \
  --profile YourSSOProfile --region us-west-2

# Update image
aws appstream update-fleet \
  --name your-project-fleet \
  --image-name your-project-image-v2 \
  --profile YourSSOProfile --region us-west-2

# Start fleet
aws appstream start-fleet \
  --name your-project-fleet \
  --profile YourSSOProfile --region us-west-2

# Wait for RUNNING state
aws appstream describe-fleets \
  --names your-project-fleet \
  --query 'Fleets[0].State' --output text \
  --profile YourSSOProfile --region us-west-2
```

### Step 7 — Clean Up Image Builder

```bash
aws appstream delete-image-builder \
  --name your-project-image-builder-v2 \
  --profile YourSSOProfile --region us-west-2
```

> Image Builders incur cost while running — always delete after image is created.

---

## User Management

### Add a New Customer User

```bash
# Create user — invite email sent automatically
aws appstream create-user \
  --user-name customer@example.com \
  --authentication-type USERPOOL \
  --first-name "Customer" \
  --last-name "Name" \
  --profile YourSSOProfile --region us-west-2

# Associate with stack
aws appstream batch-associate-user-stack \
  --user-stack-associations \
    StackName=your-project-stack,UserName=customer@example.com,AuthenticationType=USERPOOL \
  --profile YourSSOProfile --region us-west-2
```

### Disable User (Training Complete)

```bash
aws appstream disable-user \
  --user-name customer@example.com \
  --authentication-type USERPOOL \
  --profile YourSSOProfile --region us-west-2
```

### Re-enable User

```bash
aws appstream enable-user \
  --user-name customer@example.com \
  --authentication-type USERPOOL \
  --profile YourSSOProfile --region us-west-2
```

### Delete User

```bash
aws appstream delete-user \
  --user-name customer@example.com \
  --authentication-type USERPOOL \
  --profile YourSSOProfile --region us-west-2
```

### List All Users

```bash
aws appstream describe-users \
  --authentication-type USERPOOL \
  --query 'Users[*].{User:UserName,Status:Status,Enabled:Enabled}' \
  --output table \
  --profile YourSSOProfile --region us-west-2
```

---

## Fleet Scaling (When Adding More Users)

```bash
# Scale to 10 concurrent users
aws appstream update-fleet \
  --name your-project-fleet \
  --compute-capacity DesiredInstances=10 \
  --profile YourSSOProfile --region us-west-2
```

> On-Demand fleet — you only pay for instances actively streaming.
> Set DesiredInstances to your max expected concurrent users per session.

---

## Versioning Convention

| Image Name | Contents |
|---|---|
| `your-project-image` | Chrome, PuTTY, JMeter — initial PoC |
| `your-project-image-v2` | + YourApp1 Client |
| `your-project-image-v3` | + YourApp2 Client |
| `your-project-image-vN` | Increment for each new app added |

Keep previous images until new version is confirmed working — rollback is just `update-fleet --image-name your-project-image-vN-1`.

---

## Production Readiness — Custom Domain (e.g. training.your-company.com)

By default customers access AppStream via `appstream2.us-west-2.amazonaws.com`.
For production, a custom domain gives a cleaner experience — `training.your-company.com`.

### How It Works

```
Customer Browser
    │  HTTPS to training.your-company.com
    ▼
DNS (Route 53 / corporate DNS)
    │  CNAME → appstream2.us-west-2.amazonaws.com
    ▼
AWS AppStream Service → VPC Endpoint → AppStream Instance (private subnet)
```

### Step 1 — Request SSL Certificate in ACM

```bash
aws acm request-certificate \
  --domain-name training.your-company.com \
  --validation-method DNS \
  --profile YourSSOProfile --region us-west-2
```

Note the `CertificateArn` from the output — needed in Step 3.

### Step 2 — DNS Validation (IT/DNS Team)

ACM will provide a CNAME record for domain validation.
Ask the DNS/IT team to add it to the `your-company.com` zone:

```
# Validation record (example — actual values come from ACM output)
_abc123.training.your-company.com  CNAME  _xyz456.acm-validations.aws.
```

Check validation status:
```bash
aws acm describe-certificate \
  --certificate-arn <CertificateArn> \
  --query 'Certificate.Status' --output text \
  --profile YourSSOProfile --region us-west-2
```

Wait until status shows `ISSUED`.

### Step 3 — Associate Custom Domain with AppStream Stack

```bash
aws appstream create-streaming-url \
  --stack-name your-project-stack \
  --fleet-name your-project-fleet \
  --user-id admin@your-company.com \
  --profile YourSSOProfile --region us-west-2
```

Then update the stack with the ACM cert:
```bash
aws appstream update-stack \
  --name your-project-stack \
  --application-settings Enabled=true,SettingsGroup=your-project-prod \
  --profile YourSSOProfile --region us-west-2
```

> Full custom domain association via Console: AppStream → Stacks → your-project-stack → Domains → Add Domain → paste `training.your-company.com` → select ACM cert.

### Step 4 — Add DNS CNAME (IT/DNS Team)

Ask DNS/IT team to add to `your-company.com` zone:
```
training.your-company.com  CNAME  appstream2.us-west-2.amazonaws.com
```

### Result

| | Before | After |
|---|---|---|
| Customer URL | `appstream2.us-west-2.amazonaws.com/...` | `training.your-company.com` |
| SSL cert | AWS cert (may show mismatch) | your-company cert — clean |
| Experience | Works but looks internal | Professional, branded |

> **PoC:** Skip this — use default AppStream URL.
> **Production:** Implement before go-live — requires DNS team to add CNAME in `your-company.com` zone.
