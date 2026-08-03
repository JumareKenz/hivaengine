# How Drug/Service Costs Are Calculated in HIVA Claims

**Date**: 2026-06-17  
**Analysis**: Based on 30K+ historical claims from HIP database

---

## TL;DR

**Formula:** `Line Total Cost = Unit Price × Dose × Frequency × Days`

**Reality:** Providers charge their own unit prices (often different from tariff), then vetting adjusts the unit price down to match or approach the tariff.

---

## The Cost Calculation Formula

### **Standard Formula (Theoretical)**

```
Line Total = Tariff Unit Price × Dose × Frequency × Days
```

**Where:**
- **Tariff Unit Price** = Approved price per unit from `drugs.price` table
- **Dose** = Number of units per administration (e.g., 2 tablets)
- **Frequency** = Times per day (e.g., 3 = three times daily)
- **Days** = Duration of treatment (e.g., 7 days)

**Example (Paracetamol):**
```
Tariff: ₦150 per unit
Prescription: 2 tablets, 3 times daily, for 5 days

Expected Cost = ₦150 × 2 × 3 × 5 = ₦4,500
```

---

## Reality: Providers Charge Different Unit Prices

### **Actual Formula (What Providers Submit)**

```
Claimed Line Total = Provider Unit Price × Dose × Frequency × Days
```

**Providers don't use the tariff** - they use their own pricing!

---

## Real Data Examples

### **Example 1: Paracetamol (Drug 3558, Agency 90)**

**Tariff**: ₦150 per unit

| Claimed | Vetted | Dose | Freq | Days | Total Qty | Implied Provider Unit Price | Implied Vetted Unit Price |
|---------|--------|------|------|------|-----------|----------------------------|---------------------------|
| ₦11,520 | ₦1,080 | 4 | 3 | 16 | 192 | ₦60.00 | ₦5.62 |
| ₦5,760 | ₦2,160 | 4 | 3 | 8 | 96 | ₦60.00 | ₦22.50 |
| ₦600 | ₦600 | 4 | 1 | 1 | 4 | ₦150.00 | ₦150.00 |
| ₦240 | ₦240 | 4 | 1 | 1 | 4 | ₦60.00 | ₦60.00 |

**Analysis:**
- Some providers charge **₦150** (tariff rate) = Claims approved as-is
- Some providers charge **₦60** (40% of tariff) = Undercharging or different pricing structure
- Vetting adjusts the unit price, not the quantity
- Total quantity = dose × frequency × days (e.g., 4 × 3 × 16 = 192 units)

---

## Cost Patterns by Drug (Top 10 Drugs, Agency 90)

| Drug | Tariff | Avg Provider Price | Min | Max | Avg Vetted Price | Reduction % |
|------|--------|-------------------|-----|-----|------------------|-------------|
| Ciprofloxacin | ₦100 | ₦93.60 | ₦5 | ₦100 | ₦65.88 | 23.9% |
| Paracetamol | ₦150 | ₦129.72 | ₦5 | ₦150 | ₦107.30 | 13.0% |
| Amlodipine | ₦40 | ₦37.88 | ₦30 | ₦40 | ₦28.88 | 19.1% |
| Syringe/Needle | ₦70 | ₦66.37 | ₦5 | ₦70 | ₦49.39 | 19.9% |
| Omeprazole | ₦60 | ₦58.58 | ₦5 | ₦60 | ₦32.69 | 36.3% |
| Loratadine | ₦30 | ₦28.90 | ₦5 | ₦30 | ₦15.63 | 38.2% |
| Paracetamol (alt) | ₦25 | ₦22.41 | ₦10 | ₦25 | ₦3.01 | **67.7%** |
| Arteether | ₦800 | ₦727.45 | ₦5 | ₦800 | ₦562.22 | 17.6% |
| Cough Mixtures | ₦600 | ₦577.80 | ₦500 | ₦600 | ₦361.83 | 32.3% |
| Artemeter | ₦200 | ₦174.28 | ₦5 | ₦200 | ₦132.69 | 18.6% |

**Key Insights:**
1. **Provider unit prices vary widely** (₦5 to tariff rate)
2. **Most providers charge below tariff** (avg 90-96% of tariff)
3. **Vetting reduces unit price further** (avg 13-68% reduction)
4. **Tariff is the ceiling**, not the default

---

## How Vetting Adjusts Costs

### **Vetting Process**

1. **Extract claimed unit price**:
   ```
   Provider Unit Price = Claimed Total ÷ (Dose × Frequency × Days)
   ```

2. **Compare to tariff**:
   ```
   if Provider Unit Price > Tariff:
       Flag as OVERCHARGE
   ```

3. **Adjust unit price** (not quantity):
   ```
   Vetted Unit Price = min(Provider Unit Price, Tariff) × adjustment_factor
   ```

4. **Recalculate line total**:
   ```
   Vetted Total = Vetted Unit Price × Dose × Frequency × Days
   ```

### **Example: Paracetamol Overcharge**

**Claimed:**
- Provider charged: ₦60/unit
- Prescription: 4 tabs × 3 times/day × 16 days = 192 units
- **Claimed Total**: ₦60 × 192 = **₦11,520**

**Tariff:** ₦150/unit (provider is actually UNDER tariff!)

**Vetted:**
- Vetting reduces to: ₦5.62/unit (91% reduction)
- **Vetted Total**: ₦5.62 × 192 = **₦1,080**

**Why such a big reduction?**
- Dosage seems excessive (16 days for acute medication)
- Or clinical review determined lower dose appropriate
- Or suspected duplicate/fraudulent claim

---

## Why Providers Use Different Unit Prices

### **1. Procurement Cost Variance**
- Different suppliers charge different wholesale prices
- Rural facilities pay more than urban
- Generic vs branded drugs

### **2. Markup Strategies**
- Some facilities mark up cost + margin
- Others use tariff as maximum and charge less
- Government facilities may have subsidized pricing

### **3. Formulary Differences**
- Different dosage forms (tablet vs syrup)
- Different strengths (500mg vs 1000mg)
- Different presentations (strip of 10 vs bottle of 100)

### **4. Historical Pricing**
- Old contracts locked in old prices
- Tariff updated but provider pricing lags
- Regional pricing variations

---

## Data Quality Issues Found

### **Issue 1: Inconsistent Unit Prices**
- Same drug, same provider, different unit prices across claims
- Example: Paracetamol claimed at ₦60, ₦150, ₦240 (all from same agency)

### **Issue 2: Extreme Outliers**
- Some claims show ₦5/unit (loss-making)
- Some claims show 10x tariff
- Likely data entry errors

### **Issue 3: Vetted Price Reductions Don't Follow Pattern**
- Some vetted prices go below procurement cost
- Example: ₦5.62/unit when tariff is ₦150
- Suggests vetting considers factors beyond price (fraud detection, clinical appropriateness)

---

## Implications for Vetting AI

### **What We're Actually Checking**

**Not:** Is the total cost correct?  
**But:** Is the provider's unit price reasonable compared to:
1. Agency-specific tariff
2. Historical unit prices for this drug at this agency
3. Clinical appropriateness of quantity (dose × freq × days)

### **Statistical Thresholds Should Be Based On**

**Unit Price, Not Line Total:**
```python
# WRONG
if claimed_total > historical_avg_total:
    flag()

# RIGHT
claimed_unit_price = claimed_total / (dose × freq × days)
if claimed_unit_price > historical_p90_unit_price:
    flag()
```

### **Current Implementation Status**

✅ **Correctly loads**: `tariff_price`, `avg_vetted_price`, `p75_vetted_price`, `p90_vetted_price`  
✅ **Correctly calculates**: Price multiplier from submitted price vs tariff  
⚠️ **May need adjustment**: Stats are based on `vetted_price` (line total), not unit price

---

## Recommendation: Unit Price Normalization

### **Problem**

Current stats compare:
```python
submitted_price (line total) vs avg_vetted_price (line total)
```

But line totals vary by quantity (dose × freq × days), making comparison unreliable.

### **Solution**

Normalize to unit price in stats table:
```sql
ALTER TABLE drug_vetting_stats ADD COLUMN (
    avg_claimed_unit_price DECIMAL(10,2),
    avg_vetted_unit_price DECIMAL(10,2),
    p50_vetted_unit_price DECIMAL(10,2),
    p75_vetted_unit_price DECIMAL(10,2),
    p90_vetted_unit_price DECIMAL(10,2)
);

UPDATE drug_vetting_stats dvs
SET 
    avg_claimed_unit_price = (
        SELECT AVG(cs.cost / (cs.dose * cs.frequency * cs.days))
        FROM claims_services cs
        WHERE cs.drugs_id = dvs.drug_id
          AND cs.dose > 0 AND cs.frequency > 0 AND cs.days > 0
    ),
    avg_vetted_unit_price = (
        SELECT AVG(cs.vetted_price / (cs.dose * cs.frequency * cs.days))
        FROM claims_services cs
        WHERE cs.drugs_id = dvs.drug_id
          AND cs.dose > 0 AND cs.frequency > 0 AND cs.days > 0
          AND cs.vetted_price IS NOT NULL
    );
```

Then compare:
```python
# Calculate claimed unit price
claimed_unit = submitted_price / (dose * freq * days)

# Compare to historical unit prices
if claimed_unit > stats['p90_vetted_unit_price'] * 1.5:
    flag_as_overcharge()
```

---

## Summary

**Cost Formula:**
```
Line Total = Unit Price × Dose × Frequency × Days
```

**Key Facts:**
1. ✅ **Formula is consistent** across all claims
2. ✅ **Providers charge their own unit prices** (not always tariff)
3. ✅ **Tariff is the ceiling**, not the default
4. ✅ **Vetting adjusts unit price**, not quantity
5. ⚠️ **Unit prices vary 50-100% of tariff** legitimately
6. ⚠️ **Current stats compare line totals**, should compare unit prices

**Recommendation:** Normalize statistics to **unit price** for more accurate vetting thresholds.

---

**END OF COST CALCULATION DOCUMENTATION**
