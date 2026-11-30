# Model L Privacy/Terms candidate: product analytics (CANDIDATE, NOT FOR PUBLICATION)

> **Status:** candidate text only, prepared under the founder order of 30 Nov 2026 (#547 c7272436751), which supplements the final source GO c7271303104. Updated by the consolidated final delta (#547 c7277073946 F4/F5) for the executed DPA (c7275012779) and the one-year retention revision (c7275400046). Do not publish, link, bind or ship. The exact founder approval, the legal-publication GO and the effective S6 binding stay separate and closed.
>
> **What this text does not claim:**
> - No KVKK standard contract (SS-2) with PostHog. PostHog declined it.
> - No verified transfer mechanism.
> - No verified deletion bound, and no 12-month (or any) maximum: PostHog's one-year setting is a configured target, not a deletion guarantee.
> - No lawful basis.
>
> Each `⟦…⟧` slot stays open until its source exists. A slot is filled only with a verified fact, and a slot without one blocks publication. It is never guessed or worded around.

Supersedes the transfer and retention fills of §5 in `FINAL_EXACT_CONTENT_FOR_APPROVAL.md` (decision packet, SHA-256 `a88e7bbd…`; that file is not modified). The Model C draft `PRIVACY_POLICY_AMENDMENT_DRAFT.md` remains the B-9 fallback reference only.

## 1. Facts and slots

| Item | State (30 Nov 2026) | Text consequence |
|---|---|---|
| Provider | **PostHog**, retained by founder order | Named. The executed DPA names the processor **PostHog Inc.** (c7275012779), so ⟦VENDOR ENTITY⟧ may be filled with it. |
| Contract | **PostHog's standard DPA, executed** (document-verified by the founder, c7275012779, which records both signature blocks dated 2026-11-30). It is documentary evidence, not a vendor-portal or certificate-chain attestation, and it is not a transfer mechanism. The contract itself stays off GitHub. | ⟦DPA⟧ may be filled: "PostHog’s standard data processing agreement" (G2-1 evidenced). |
| Data location | AxisAI's code sends only to PostHog's **EU cloud** endpoints (`posthog_transport`, region `eu`). Subprocessors, support and backup locations are not verified. | ⟦LOCATION⟧ stays open until G2-1/G2-2 document every location. |
| KVKK Art. 9 transfer mechanism | **UNRESOLVED.** The SS-2 route was declined, and the standard DPA does not establish one. | ⟦MECHANISM⟧ stays **open**. No sentence names a mechanism, a contract signature or an Authority notification until one exists (G2-3). |
| Lawful basis per event variant | **Unresolved (D4)** | ⟦BASIS⟧ stays open. |
| Event list | Candidate 7 events / 10 enum variants (F4); not bound (S6 HOLD) | ⟦EVENT LIST⟧ is a subset of what D4 clears. |
| Vendor retention | **Target: PostHog's one-year setting** (founder, c7275400046), founder-reported and **not read back**. The earlier one-month estimate (oldest events about 2 months old at deletion, backups about 2 weeks later) is vendor-reported evidence only. Neither is a verified maximum; person profiles persist until deleted. **B-8 revised is open:** the effective live/backup/restore age including deletion lag must be evidenced and accepted. | ⟦RETENTION⟧ stays open as a bound. Never write "12 months", "one year" or any number as a maximum until B-8 is accepted. |
| AxisAI-side controls | Implemented in source, closed (S2–S5): unsent events expire within 48 hours, objection deletes unsent events and triggers vendor deletion, account deletion triggers vendor deletion, no retroactive events, a fresh code after objection is lifted. The random code is **effectively rotated within 60 days**. The longitudinal target keeps one code for the accepted observation window (`product_analytics/longitudinal.py`, inert, `ACCEPTED = None`). | Stated as facts of AxisAI's own processing. The code's lifetime is ⟦SUBJECT AGE⟧, filled only from the accepted budget. |

## 2. Public Privacy Notice §8A (Model L): EN

```text
8A. App product analytics
AxisAI records a limited set of product usage events to understand how people complete setup, create training plans and use Coach, and where features fail, so that we can improve the app. Our server records these events from actions you complete in AxisAI; the app does not collect them from your device. ⟦BASIS⟧ You can object at any time, as described below, and your choice does not affect your access to AxisAI features.

We record only these events: ⟦EVENT LIST⟧. We use a randomly assigned code that AxisAI can link to your account and that we replace after at most ⟦SUBJECT AGE⟧. We do not send your account details, messages, plan contents, health measurements, workout, nutrition, food or check-in records, onboarding answers, photos, device or advertising identifiers or your IP address. We record no events from before you were shown this notice in the app. We do not use this information for ads or for tracking across other companies’ apps and websites.

AxisAI sends these events through its server to PostHog (⟦VENDOR ENTITY⟧), our analytics processor, under ⟦DPA⟧. Event data is hosted in ⟦LOCATION⟧. ⟦MECHANISM⟧ ⟦RETENTION⟧ Unsent event records expire within 48 hours.

To object, switch off Product analytics in Settings → Privacy & Data. Your choice applies to your account on all your devices. AxisAI then stops recording new events for your account, deletes unsent events and asks PostHog to delete previously sent events. If you switch Product analytics back on later, only new events are recorded under a new code. Account deletion also asks PostHog to delete previously sent events. You can also object or exercise your other rights as described in section 11 or by contacting privacy@axisaiapp.com.
```

## 3. Public Privacy Notice §8A (Model L): TR

```text
8A. Uygulama ürün analitiği
AxisAI, kullanıcıların kurulumu nasıl tamamladığını, antrenman planlarını nasıl oluşturduğunu, Koç’u nasıl kullandığını ve hangi işlevlerde hata yaşandığını anlayarak uygulamayı geliştirmek için sınırlı sayıda ürün kullanım olayını kaydeder. Bu olayları, AxisAI’da tamamladığınız işlemlerden sunucumuz kaydeder; uygulama bunları cihazınızdan toplamaz. ⟦HUKUKİ SEBEP⟧ Aşağıda açıklandığı şekilde istediğiniz zaman itiraz edebilirsiniz; seçiminiz AxisAI işlevlerine erişiminizi etkilemez.

Yalnızca şu olayları kaydederiz: ⟦OLAY LİSTESİ⟧. AxisAI’ın hesabınızla ilişkilendirebildiği, rastgele oluşturulan ve en geç ⟦KOD SÜRESİ⟧ bir değiştirdiğimiz bir kod kullanırız. Hesap bilgilerinizi, mesajlarınızı, plan içeriklerinizi, sağlık ölçümlerinizi, antrenman, beslenme, yiyecek veya haftalık değerlendirme kayıtlarınızı, kurulum yanıtlarınızı, fotoğraflarınızı, cihaz veya reklam tanımlayıcılarınızı ya da IP adresinizi göndermeyiz. Bu bildirim size uygulamada gösterilmeden önceki döneme ait hiçbir olayı kaydetmeyiz. Bu bilgileri reklam veya farklı şirketlerin uygulamaları ve internet siteleri arasında takip amaçlarıyla kullanmayız.

AxisAI bu olayları sunucusu üzerinden, ⟦VERİ İŞLEME SÖZLEŞMESİ⟧ kapsamında analitik veri işleyenimiz PostHog’a (⟦VERİ İŞLEYEN⟧) gönderir. Olay verileri ⟦KONUM⟧ barındırılır. ⟦AKTARIM MEKANİZMASI⟧ ⟦SAKLAMA⟧ Henüz gönderilmemiş olay kayıtları en geç 48 saat içinde silinir.

İtiraz etmek için Ayarlar → Gizlilik ve veriler bölümünden Ürün analitiği seçeneğini kapatın. Seçiminiz tüm cihazlarınızda hesabınız için geçerlidir. Bunun üzerine AxisAI hesabınız için yeni olay kaydetmeyi durdurur, gönderilmemiş olayları siler ve daha önce gönderilen olayların silinmesini PostHog’dan talep eder. Ürün analitiğini daha sonra yeniden açarsanız yalnızca yeni olaylar yeni bir kodla kaydedilir. Hesabın silinmesi de daha önce gönderilen olayların silinmesini PostHog’dan talep eder. İtiraz hakkınızı ve diğer haklarınızı 11. bölümde açıklandığı şekilde veya privacy@axisaiapp.com adresine yazarak da kullanabilirsiniz.
```

## 4. Slot fills: what may and may not be written

| Slot (EN / TR) | Fill allowed only when | Candidate fill | Never write |
|---|---|---|---|
| ⟦DPA⟧ / ⟦VERİ İŞLEME SÖZLEŞMESİ⟧ | the standard DPA is executed (G2-1) | "PostHog’s standard data processing agreement" / "PostHog’un standart veri işleme sözleşmesi" | that a DPA is in force before execution |
| ⟦VENDOR ENTITY⟧ / ⟦VERİ İŞLEYEN⟧ | the executed DPA names the entity | "PostHog Inc." (named in the executed DPA, c7275012779) | an entity not in the executed DPA |
| ⟦LOCATION⟧ / ⟦KONUM⟧ | G2-1/G2-2 document every processing, support, log and backup location | from the executed DPA and dated subprocessor list | "only in Frankfurt/the EU" without that list |
| ⟦MECHANISM⟧ / ⟦AKTARIM MEKANİZMASI⟧ | an applicable KVKK Art. 9 mechanism exists and, where required, is notified (G2-3) | the exact mechanism actually executed, plus section 9 reference | "standard contract", "notified to the Authority" or any mechanism not in force. **Publication is blocked while this slot is open.** |
| ⟦SUBJECT AGE⟧ / ⟦KOD SÜRESİ⟧ | the longitudinal budget is accepted (`longitudinal.ACCEPTED`, B-8 revised) | the accepted subject age, e.g. "⟦D⟧ days" / "⟦D⟧ günde"; until then the frozen effective value "60 days" / "60 günde" | a lifetime longer than the code enforces |
| ⟦RETENTION⟧ / ⟦SAKLAMA⟧ | B-8 revised / G2-5 verified, so the bound is a verified fact | "We keep raw event data for at most ⟦N⟧ days from the event, including deletion and backup expiry." (N = the accepted raw budget; the earlier "N ≤ 90" is superseded for Model L by c7275400046) | a 90-day (or any) guarantee before B-8 is verified. **Interim truthful candidate, only if the founder chooses to publish before B-8** (it does not unblock activation): "PostHog deletes raw events under its retention setting in monthly batches; according to PostHog, the oldest events are about two months old when deleted and backup copies expire about two weeks later." / "PostHog, saklama ayarı uyarınca ham olayları aylık gruplar hâlinde siler; PostHog’un bildirdiğine göre en eski olaylar silindiklerinde yaklaşık iki aylıktır ve yedek kopyaların süresi yaklaşık iki hafta sonra dolar." |
| ⟦BASIS⟧ / ⟦HUKUKİ SEBEP⟧ | D4 written determination per variant | per D4 | an inferred basis |
| ⟦EVENT LIST⟧ / ⟦OLAY LİSTESİ⟧ | D4 clears each variant and S6 binds it | §5 phrase list of the decision packet, trimmed to cleared variants | any uncleared, health-adjacent, device or content event |

## 5. Privacy Notice §9 recipient entry (Model L)

- **EN:** PostHog (⟦VENDOR ENTITY⟧): app product analytics as described in section 8A, under ⟦DPA⟧. ⟦MECHANISM⟧
- **TR:** PostHog (⟦VERİ İŞLEYEN⟧): 8A bölümünde açıklanan uygulama ürün analitiği, ⟦VERİ İŞLEME SÖZLEŞMESİ⟧ kapsamında. ⟦AKTARIM MEKANİZMASI⟧

The earlier fill "…notified to the Personal Data Protection Authority" is removed. It assumed the declined SS-2.

## 6. In-app notice and Settings row

Unchanged from §5.4 and §5.5 of the decision packet, except for two body changes:
- the vendor is named "PostHog";
- "raw events are kept for at most 90 days" is replaced by ⟦RETENTION_SHORT⟧, filled only from a verified B-8 bound.

The sheet is one-time and non-blocking. It is not a consent step, and dismissing it never opts anyone in. Settings shows server state only.

## 7. Terms of Use candidate addition (EN/TR)

```text
EN: AxisAI records limited product usage events to improve the app, as described in section 8A of the Privacy Notice. You can turn this off at any time in Settings → Privacy & Data; doing so does not affect your access to AxisAI.
TR: AxisAI, uygulamayı geliştirmek için Gizlilik ve Aydınlatma Metni’nin 8A bölümünde açıklandığı şekilde sınırlı ürün kullanım olaylarını kaydeder. Bunu istediğiniz zaman Ayarlar → Gizlilik ve veriler bölümünden kapatabilirsiniz; bu, AxisAI’a erişiminizi etkilemez.
```

This sentence makes no basis, transfer or retention claim. It is a candidate for the separate Terms publication path (B-4), and the founder can approve or drop it.

## 8. Activation dependency (exact)

Publication and activation are blocked by:
1. the KVKK Art. 9 transfer mechanism (**unresolved**, SS-2 declined);
2. D4;
3. B-8 revised / G2-5: the actual one-year setting readback and an evidenced, accepted live/backup/restore age and deletion lag (the exact `longitudinal.ACCEPTED` budget);
4. G2-2 (actual project region and dated onward locations); G2-1, the executed DPA and entity PostHog Inc., is **evidenced** (c7275012779);
5. exact founder approval of the filled text;
6. the legal-publication GO;
7. the S6 binding.

Source is complete and closed: `MODEL_L_AVAILABLE=False`, notice None, allowlist empty, capture OFF. See [`ACTIVATION_HANDOFF.md`](ACTIVATION_HANDOFF.md) §Founder order.
