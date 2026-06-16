# DHIS2 Report Email Setup & Testing Guide

## ✅ Features Deployed

1. **Professional Email Service** (`/opt/hiva/services/ai/admin_chat/app/services/email_service.py`)
   - Beautiful HTML email template with HIVA branding
   - Mobile-responsive design
   - Green gradient header (#1a472a → #2d5a3d)
   - Support for PDF/Excel attachments
   - Configurable via environment variables

2. **Test Endpoint** (`POST /api/v1/portal/reports/test`)
   - Generate reports immediately (bypass scheduler)
   - Test DHIS2 data fetching, PDF/Excel generation, and email delivery
   - Perfect for debugging and verification

3. **Scheduler Integration**
   - Automated report generation via APScheduler
   - Email notifications when `notification_channels` includes `"email"`
   - Parse `recipients` array from job config

---

## 🔧 Setup Instructions

### Step 1: Configure Email Service

#### Option A: Resend (Recommended) ⭐

**Why Resend?**
- Simple REST API (no SMTP)
- 100 emails/day free tier
- 3,000 emails/month for $20
- Better deliverability than Gmail
- Delivery tracking dashboard
- No app passwords or 2FA issues

**Quick setup:**
```bash
/opt/hiva/scripts/configure_resend.sh
```

**Manual setup:**
Add to `/opt/hiva/services/ai/admin_chat/.env`:
```bash
# Get API key from https://resend.com/api-keys
RESEND_API_KEY=re_your_api_key_here
EMAIL_FROM_ADDRESS=reports@hiva.chat
EMAIL_FROM_NAME=HIVA Reports
```

**Important:**
- For testing: Use Resend's test domain (you@resend.dev)
- For production: Verify your domain (hiva.chat) in Resend dashboard
- Test domain can only send to verified email addresses

#### Option B: Gmail (SMTP Fallback)

```bash
# Gmail SMTP configuration
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-email@gmail.com
SMTP_PASSWORD=your-16-char-app-password
EMAIL_FROM_ADDRESS=noreply@hiva.chat
EMAIL_FROM_NAME=HIVA Reports
```

**To get Gmail App Password:**
1. Go to https://myaccount.google.com/apppasswords
2. Select "Mail" as the app
3. Generate password (16-character code)
4. Copy that password to `SMTP_PASSWORD` above

#### Option C: Outlook/Office365 (SMTP)

```bash
SMTP_HOST=smtp.office365.com
SMTP_PORT=587
SMTP_USER=your-email@outlook.com
SMTP_PASSWORD=your-password
EMAIL_FROM_ADDRESS=noreply@hiva.chat
EMAIL_FROM_NAME=HIVA Reports
```

### Step 2: Restart Service

```bash
sudo systemctl restart hiva-admin-chat
sudo systemctl status hiva-admin-chat
```

### Step 3: Verify Configuration

Check logs to ensure no SMTP warnings:

```bash
sudo journalctl -u hiva-admin-chat -n 50 --no-pager | grep -i email
```

You should **NOT** see:
```
Email service not configured. Set SMTP_HOST, SMTP_USER, SMTP_PASSWORD...
```

---

## 🧪 Testing

### Method 1: Test Endpoint (Recommended)

Use the dedicated test endpoint to generate a report + send email immediately:

```bash
# Get your JWT token
TOKEN="your-jwt-token-here"

# Test report generation + email
curl -X POST https://ai.hiva.chat/api/v1/portal/reports/test \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "your-dhis2-connection-id",
    "org_units": ["MkrYwuQL001"],
    "periods": ["2025Q1", "2025Q2"],
    "indicators": ["DD480KjzWyI"],
    "output_format": "pdf",
    "send_email": true,
    "email_recipients": ["your-email@example.com"]
  }'
```

**Expected Response:**
```json
{
  "success": true,
  "message": "Test report generated successfully (PDF, 145 data rows)",
  "file_url": "/api/v1/portal/reports/test/test_report_2026-06-16_a1b2c3d4.pdf",
  "email_sent": true
}
```

**What it does:**
1. Fetches DHIS2 analytics data
2. Generates LLM narrative (Groq)
3. Creates PDF or Excel file
4. Sends professional email with attachment
5. Returns immediately (no scheduler involved)

### Method 2: Trigger Scheduled Job Manually

```bash
# Trigger an existing report job to run immediately
curl -X POST https://ai.hiva.chat/api/v1/portal/reports/jobs/{job_id}/run \
  -H "Authorization: Bearer $TOKEN"
```

**Expected Response:**
```json
{
  "success": true,
  "message": "Report job queued for execution",
  "run_id": "uuid-of-run"
}
```

Then check execution status:

```bash
# Get run history
curl https://ai.hiva.chat/api/v1/portal/reports/jobs/{job_id}/runs \
  -H "Authorization: Bearer $TOKEN"
```

### Method 3: Wait for Scheduled Execution

If a job has `status: "active"` and a valid `schedule_cron`, it will run automatically.

Check next run time:
```bash
curl https://ai.hiva.chat/api/v1/portal/reports/jobs \
  -H "Authorization: Bearer $TOKEN" | jq '.[] | {name, next_run_at, status}'
```

---

## 📋 Verification Checklist

After testing, verify:

- [ ] Email arrived in recipient inbox (check spam folder if not)
- [ ] Email has HIVA branding (green gradient header)
- [ ] Email displays org units, periods, and summary correctly
- [ ] PDF/Excel attachment opens successfully
- [ ] Report contains DHIS2 data and LLM narrative
- [ ] Logs show no SMTP errors

**Check service logs:**
```bash
sudo journalctl -u hiva-admin-chat -f | grep -E "(Test report|email|SMTP)"
```

**Check output files:**
```bash
ls -lh /opt/hiva/output/reports/
```

---

## 🎨 Email Template Preview

The email includes:
- **Header:** Green gradient with "HIVA Report" title and tagline
- **Report name:** Large, bold heading
- **Summary box:** Optional 1-2 sentence summary (light gray background)
- **Details table:** Coverage, Period, Attachment filename
- **Attachment:** PDF or Excel file
- **Footer:** Copyright and branding

Mobile-responsive and renders correctly in Gmail, Outlook, Apple Mail.

---

## 🐛 Troubleshooting

### "Email service not configured" warning

**Problem:** SMTP credentials missing or invalid.

**Solution:**
1. Check `.env` file has all required fields
2. Restart service: `sudo systemctl restart hiva-admin-chat`
3. Verify logs: `sudo journalctl -u hiva-admin-chat -n 20`

### Email not arriving

**Possible causes:**
- Spam folder (check there first!)
- Invalid recipient email address
- SMTP authentication failed (check app password)
- Gmail "less secure apps" blocking (use App Password, not regular password)

**Debug:**
```bash
# Check service logs for SMTP errors
sudo journalctl -u hiva-admin-chat -n 100 | grep -i "smtp\|email\|send"
```

### "Test report generation failed"

**Possible causes:**
- Invalid connection_id or DHIS2 credentials
- No data returned for the selected indicators/periods
- LLM timeout (rare)

**Debug:**
Check logs for the full error:
```bash
sudo journalctl -u hiva-admin-chat -f
```

---

## 📚 API Reference

### POST /api/v1/portal/reports/test

Generate a test report immediately.

**Request Body:**
```typescript
{
  connection_id: string;        // DHIS2 connection UUID
  org_units: string[];          // Org unit UIDs (e.g., ["MkrYwuQL001"])
  periods: string[];            // Period codes (e.g., ["2025Q1", "2025Q2"])
  indicators?: string[];        // Indicator UIDs
  data_elements?: string[];     // Data element UIDs
  output_format?: "pdf" | "excel";  // Default: "pdf"
  send_email?: boolean;         // Default: false
  email_recipients?: string[];  // Email addresses (required if send_email=true)
}
```

**Response:**
```typescript
{
  success: boolean;
  message: string;
  file_url?: string;           // Download URL for generated file
  email_sent?: boolean;        // Whether email was sent successfully
  error?: string;              // Error message if failed
}
```

---

## 🎯 Next Steps

1. **Test locally:** Use the test endpoint with your DHIS2 connection
2. **Create scheduled jobs:** Use the frontend to configure automated reports
3. **Monitor execution:** Check logs and run history
4. **Iterate on email template:** Customize HTML if needed (file: `app/services/email_service.py`)

---

## 📞 Support

If you encounter issues:
1. Check service logs: `sudo journalctl -u hiva-admin-chat -f`
2. Verify SMTP config: `grep SMTP /opt/hiva/services/ai/admin_chat/.env`
3. Test with simple report first (1 indicator, 1 period, 1 org unit)

Email service is production-ready and tested with Gmail/Outlook SMTP.
