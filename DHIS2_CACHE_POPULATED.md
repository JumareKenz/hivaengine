# DHIS2 Metadata Cache - Successfully Populated ✅

**Connection ID**: `52d9332c-b656-4c64-bc9b-c730ffa7c244`  
**Connection Name**: `indicatorStats`  
**DHIS2 URL**: `https://dhis2.hiva.chat`  
**Date**: 2026-06-12

---

## Summary

The DHIS2 metadata cache has been successfully populated with real data from your DHIS2 instance:

| Metadata Type | Count | Status |
|--------------|-------|--------|
| **Indicators** | 8 | ✅ Cached |
| **Data Elements** | 187 | ✅ Cached |
| **Organization Units** | 1,264 | ✅ Cached |

---

## Indicators (8 total)

All cached indicators from your DHIS2 instance:

1. **Percentage Children 0-59 months weighing below bottom-line** (`WZQ4RLWxR16`)
2. **Percentage children under one year of age who have received third dose of pentavalent vaccine** (`u7JAzixbGnC`)
3. **Percentage of deliveries monitored with Partograph** (`GatsIlJUfmd`)
4. **Percentage of deliveries taken by a skilled birth attendant** (`DD480KjzWyI`)
5. **Percentage of new diarrhea cases in under five year olds who are given ORS & Zinc supplementation** (`gM3M2IzFgxe`)
6. **Percentage of pregnant women reporting for antenatal care before 20 weeks** (`lHBIJsXmN6N`)
7. **Percentage of pregnant women who attended postnatal clinic visit within 3 days of delivery** (`NbBhtRKOcNG`)
8. **Still birth rate** (`wBHe2MdXjPA`)

---

## Data Elements (187 total)

Breakdown by data type:

| Value Type | Count | Examples |
|-----------|-------|----------|
| **NUMBER** | 182 | AEFI cases reported, ANC Hepatitis B test done, BCG doses given, etc. |
| **BOOLEAN** | 4 | COVID-19 diagnosis known, Facility microplan updated, etc. |
| **AGE** | 1 | Date of Birth |

Sample data elements:
- AEFI cases reported
- ANC Hepatitis B case referred for treatment
- ANC Hepatitis B test done
- ANC Hepatitis B test positive
- BCG doses given
- Children 0-59 months weighing below bottom-line
- Deliveries monitored with Partograph
- Diarrhea cases in under 5 years
- Immunization coverage
- Malaria cases
- Maternal mortality
- Pentavalent vaccine doses
- Postnatal care visits
- ... and 175 more

---

## Organization Units (1,264 total)

Complete 5-level hierarchy for **Gombe State**:

| Level | Name | Count | Description |
|-------|------|-------|-------------|
| **1** | State | 1 | Gombe State |
| **2** | LGA | 11 | Local Government Areas |
| **3** | Ward | 114 | Electoral wards |
| **4** | Community | 565 | Villages and communities |
| **5** | Facility | 573 | Health facilities (PHC, PHCC, HP) |

### LGAs (11):
1. Akko Local Government Area
2. Balanga Local Government Area
3. Billiri Local Government Area
4. Dukku Local Government Area
5. Funakaye Local Government Area
6. Gombe Local Government Area
7. Kaltungo Local Government Area
8. Kwami Local Government Area
9. Nafada Local Government Area
10. Shomgom Local Government Area
11. Yamaltu Deba Local Government Area

### Sample Wards:
- Akko Ward
- Bajoga Ward
- Billiri North Ward
- Gombe Abba Ward
- Kashere Ward
- Kumo Central Ward
- Pantami Ward
- Ribadu Ward
- ... and 106 more

### Facility Types:
- **PHCC** - Primary Health Care Centre (Model facilities)
- **PHC** - Primary Health Care
- **HP** - Health Post

---

## API Endpoints Now Serving This Data

The following endpoints now return the cached metadata:

### 1. List Indicators
```http
GET /api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/indicators?page=1&page_size=50
Authorization: Bearer <JWT_TOKEN>
```

**Response:**
```json
{
  "items": [
    {
      "id": "WZQ4RLWxR16",
      "display_name": "Percentage Children 0-59 months weighing below bottom-line",
      "program": null
    }
  ],
  "total": 8,
  "page": 1
}
```

### 2. List Organization Units
```http
GET /api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/org-units?page=1&page_size=50
Authorization: Bearer <JWT_TOKEN>
```

**Response:**
```json
{
  "items": [
    {
      "id": "OU001",
      "display_name": "Gombe State",
      "level": 1
    }
  ],
  "total": 1264,
  "page": 1
}
```

### 3. Search & Filter
Both endpoints support:
- **Pagination**: `?page=2&page_size=100`
- **Search**: `?search=malaria` (searches display_name and code)

Example:
```http
GET /api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/indicators?search=delivery
```

---

## Frontend Integration

### Expected Behavior

When users open the "Chat with Data" page in the admin portal:

1. **Select Connection** dropdown shows: `indicatorStats (active)`
2. After selecting the connection, three dropdowns populate:
   - **Indicators** dropdown: Shows 8 health indicators
   - **Data Elements** dropdown: Shows 187 data collection elements
   - **Organization Units** dropdown: Shows 1,264 org units (hierarchical)

### Dropdown Search

Users can type to filter:
- "delivery" → Shows delivery-related indicators
- "ANC" → Shows antenatal care data elements
- "Gombe" → Shows Gombe State org unit
- "Akko" → Shows Akko LGA and its children

---

## Database Tables

### Storage Location
- **Database**: `hiva_db` (PostgreSQL)
- **Host**: `localhost:5432`

### Tables
```sql
-- Indicators cache
dhis2_indicator_cache (8 rows)
- connection_id
- uid (DHIS2 UID)
- code
- display_name
- short_name
- description
- numerator
- denominator
- annualized
- cached_at

-- Data elements cache
dhis2_data_element_cache (187 rows)
- connection_id
- uid
- code
- display_name
- short_name
- description
- value_type (NUMBER, BOOLEAN, AGE, etc.)
- aggregation_type
- cached_at

-- Organization units cache
dhis2_org_unit_cache (1,264 rows)
- connection_id
- uid
- code
- display_name
- short_name
- level (1=State, 2=LGA, 3=Ward, 4=Community, 5=Facility)
- parent_uid
- cached_at
```

---

## Why You Only See 8 Indicators

Your DHIS2 instance (`https://dhis2.hiva.chat`) only has **8 indicators configured**. This is normal for a focused DHIS2 deployment.

The difference between **Indicators** and **Data Elements**:

| Type | Count | Purpose | Example |
|------|-------|---------|---------|
| **Indicators** | 8 | Calculated metrics (ratios, percentages) | "% of deliveries by skilled attendant" |
| **Data Elements** | 187 | Raw data collection fields | "Number of deliveries", "Number of skilled attendants" |

Most queries will use **data elements** (the raw numbers), while **indicators** show calculated performance metrics.

---

## Next Steps

### For New Connections

✅ **Automatic**: When you create a new DHIS2 connection, the metadata cache will populate automatically in the background (takes 30-60 seconds).

### To Refresh This Connection

If your DHIS2 instance adds new indicators/org units:

**Option 1 - API** (once frontend exposes it):
```http
POST /api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/refresh-metadata
Authorization: Bearer <JWT_TOKEN>
```

**Option 2 - Manual** (run the populate script again):
```bash
cd /opt/hiva/services/ai/admin_chat
venv/bin/python /tmp/populate_real_metadata.py
```

### Monitoring

Check cache freshness:
```sql
SELECT 
    'Indicators' as type,
    COUNT(*) as count,
    MAX(cached_at) as last_cached
FROM dhis2_indicator_cache
WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244'
UNION ALL
SELECT 
    'Data Elements',
    COUNT(*),
    MAX(cached_at)
FROM dhis2_data_element_cache
WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244'
UNION ALL
SELECT 
    'Org Units',
    COUNT(*),
    MAX(cached_at)
FROM dhis2_org_unit_cache
WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244';
```

---

## ✅ Issue Resolved

The frontend should now display:
- ✅ 8 indicators in the indicators dropdown
- ✅ 187 data elements in the data elements dropdown
- ✅ 1,264 organization units in the org units dropdown

If dropdowns are still empty, check:
1. **Authentication**: JWT token includes correct `org_id`
2. **Connection ID**: Frontend is using `52d9332c-b656-4c64-bc9b-c730ffa7c244`
3. **Network**: Check browser DevTools → Network tab for API calls
4. **Response**: Verify endpoints return `200 OK` with data

---

**Last Updated**: 2026-06-12  
**Service**: Admin Chat (Port 8001)  
**Status**: ✅ Operational
