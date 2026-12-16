# Auth E-postaları — Cognito + Resend Mimarisi (Resend Sprint 3)

Cognito kimlik sağlayıcı olarak kalır (hesaplar, şifreler, kodlar, JWT'ler,
güvenlik politikaları); **kullanıcıya giden e-posta deneyimi** Resend'e taşındı.
Uygulama HİÇBİR koşulda kendi doğrulama/sıfırlama kodu üretmez.

## Mimari

```
                          ┌── kod e-postaları (doğrulama + sıfırlama) ──┐
Kullanıcı → Flask ── boto3 ──► Cognito ── kod üretir, KMS ile şifreler
                                  │
                                  ▼
                    CustomEmailSender Lambda (infra/cognito-email-sender)
                       kodu çözer → email_templates → Resend API
                                  │
                                  ▼
                        AxisAI markalı e-posta

                          ┌── olay e-postaları (kodsuz) ──┐
Flask (auth.py) ── app/services/email_service.py (Resend SDK) ──► Resend
   • hoş geldin        (verify_confirm başarısı sonrası)
   • şifren değişti    (reset_password_confirm başarısı sonrası)
```

## E-posta envanteri

| E-posta | Tetikleyen | Gönderen | Şablon |
|---|---|---|---|
| Doğrulama kodu | Cognito `SignUp` / `ResendCode` | Lambda → Resend | `verification_code_email` |
| Sıfırlama kodu | Cognito `ForgotPassword` | Lambda → Resend | `reset_code_email` |
| Hoş geldin | `POST /verify` başarısı | Flask → Resend | `welcome_email` |
| Şifren değiştirildi | `POST /reset-password` başarısı | Flask → Resend | `password_changed_email` |

Şablonların tek kaynağı **`app/services/email_templates.py`** (saf stdlib —
Lambda'da da çalışsın diye). Lambda'daki kopya bayt-bayt aynı olmalı;
`tests/test_email_templates_sync.py` bunu zorlar. Ortak kabuk
(`render_branded_email`) mobil uygulamanın Axis Signal sistemini
(axisai-mobile `docs/design/axis-signal/VISUAL_SYSTEM.md`,
`lib/app/theme/axisai_tokens.dart`) izler: açık tema satır-içi varsayılan
(canvas #F3F5FA, kart #FFFFFF, metin #0A1020), koyu tema `prefers-color-scheme`
ile (#080D1A / #0F1628 / #F1F4FB), tek marka mavisi #2A62F5 (CTA satırı destekli; auth e-postalarında buton yok), resmi
kilit = holo "A" uygulama simgesi (`https://www.axisaiapp.com/icon-holo.png`,
statik, alıcıdan bağımsız) + "AxisAI" metni. Uzak web fontu yok (platform
yazı tipi). Gizli preheader HTML gelen-kutusu önizlemesini doldurur; HTML'den önizleme
çıkaran istemcide kod önizleme satırına düşmez (düz-metin parçası değişmedi). Eski Aurora Axis mor/camgöbeği paleti ve "AXIS·AI" wordmark'ı
BRAND-1 (2026-10-26) ile emekliye ayrıldı.

Doğrulama e-postası her iki modda da koyu mobil kartını kullanır; altı haneli
kod daha büyük; CTA butonu YOKTUR (2026-12-15: `/verify` hedefi landing sitesinde 404 idi): kod, uygulamadaki doğrulama ekranına girilir ve HTML + düz metin bunu söyler. Cognito'nun onboarding öncesi ad alanı
dahili kullanıcı adı olabileceğinden HTML ve düz metinde nötr selamlama
kullanılır. Şifre sıfırlama e-postasında da CTA butonu YOKTUR (2026-12-16:
`/reset-password` hedefi de 404 idi): kod, uygulamadaki şifre sıfırlama ekranına
girilir; kodun kısa süre geçerli olduğu ve güvenlik notu korunur. Hoş geldin ve
şifren-değişti e-postalarında da CTA butonu ve web bağlantısı YOKTUR (2026-12-16:
`/login` ve `/forgot-password` www'de 404 idi): hoş geldin "AxisAI uygulamasını
aç" der; şifren-değişti, uygulamanın giriş ekranındaki "Şifreni mi unuttun?"
akışını gösterir, güvenlik uyarısı ve hello@axisaiapp.com destek satırı korunur.
Önce/sonra önizlemeleri ve
istemci doğrulama sınırları: [tasarım incelemesi](design/verification-email/README.md).

## Şifre sıfırlama akışı (Sprint 3'te eklendi)

- `GET/POST /forgot-password` — kullanıcı adı alır, `cognito_service.forgot_password`
  çağırır. Yanıt hesap-numaralandırmasına karşı JENERİKTİR: kullanıcı yok /
  doğrulanmamış / bilinmeyen hata → yine "kod gönderildi" (yalnızca Cognito'nun
  throttle'ı dürüst 429 döner). Rate limit: **5 / 15 dk**.
- `GET/POST /reset-password` — kullanıcı adı + kod + yeni şifre;
  `cognito_service.confirm_forgot_password`. Kod/şifre kuralları Cognito'nundur.
  Rate limit: 10 / 15 dk. Başarıda bilgilendirme e-postası best-effort gider.
- Başarılı sıfırlama **TÜM oturumları KAPATIR** — web VE mobil.
  `_revoke_all_sessions_after_credential_change(user.id)` tek giriş noktasıdır:
  1. `mobile_auth.revoke_all_for_user(user.id)` ÖNCE hesabın
     `User.credential_epoch` sayacını tek bir UPDATE ile artırıp COMMIT eder
     (`_fence_credential_change`). Bunun sebebi bir yarış: mobil `login`
     Cognito'ya ağ üzerinden gider ve `MobileAuthSession` satırını ancak
     dönüşte yazar, yani ESKİ şifreyle doğrulanmış bir giriş, iptal edilecek
     aileler toplandıktan SONRA kendi ailesini yaratabilir. `login` bu sayacı
     sağlayıcı çağrısından ÖNCE okur ve INSERT'ten hemen önce satır kilidi
     altında (`SELECT ... FOR UPDATE`) tekrar okur; değerler ayrılıyorsa oturum
     hiç doğmaz (401 `AUTH_INVALID_CREDENTIALS`,
     reason `credential_changed_during_login`). Kilit yüzünden yalnızca iki
     sıralama mümkündür: ya sayacın COMMIT'i önce olur ve giriş reddedilir, ya
     da aile önce COMMIT olur ve arkadan gelen tarama onu GÖRÜR. Saat, timeout
     veya zaman karşılaştırması yoktur. Sayacın artırılması, kullanıcının hiç
     canlı mobil oturumu olmasa BİLE çalışır — taramanın kapatamayacağı tek
     durum budur, çünkü o aile henüz yoktur. Ardından aynı fonksiyon HER canlı
     mobil ailesini (`MobileAuthSession`) `revoked_reason="credential_change"`
     ile iptal eder ve saklı sağlayıcı şifre metnini temizler. Bu adım ZORUNLUDUR
     çünkü `mobile_auth.authenticate_access` saklı access token'ı ÇEVRİMDIŞI
     doğrular — sağlayıcı tarafındaki hiçbir değişikliği GÖRMEZ; opak kimlik
     bilgisi yalnızca aile satırı iptal edilince ölür. Kalıcılaştırılamazsa
     route 200 DEĞİL 503 döner (`auth.reset_sessions_not_cleared`): "hiçbir
     oturum canlı değil" ile "kontrol edemedim" aynı görünmemelidir.
  2. `session_store.delete_for_user(user.id)` sunucu tarafındaki bütün Cognito
     oturum satırlarını siler ve Flask-Login durumu temizlenir (web oturumu
     satırıyla birlikte ölür — `require_auth` her istekte satırı çözer).
  3. En son, **best-effort** olarak her saklı refresh token'ı Cognito'da
     `revoke_token` ile iptal eder. `ConfirmForgotPassword` refresh token'ları
     revoke ETMEZ; bu route kimlik doğrulanmamış çalıştığı için `GlobalSignOut`
     (kullanıcının access token'ını ister) ve `AdminUserGlobalSignOut` (bu
     UNSIGNED public client'ta olmayan AWS kimliğini ister) KULLANILAMAZ —
     token-başına revoke aynı kümeye (uygulamanın kendi verdiği her oturum)
     ulaşır. Bloklayıcı sağlayıcı turları olduğu için PAYLAŞILAN
     `blocking_concurrency_slot` altında ve `_PROVIDER_REVOKE_LIMIT` ile
     sınırlıdır; kapasite reddi veya sağlayıcı hatası sıfırlamayı DÜŞÜRMEZ
     (oturumları bitiren adım yereldir).

## Kod e-postalarının dili (LP-14)

Dil otoritesi **`User.language`**'dir (`tr` | `en`). Kod e-postalarını yalnızca
Lambda render ettiği için dil olaya iki taşıyıcıyla ulaşır:

| Akış | Backend gönderir | Lambda'nın gördüğü |
|---|---|---|
| SignUp | doğrulanmış kayıt dili → `ClientMetadata={"language": x}` **ve** standart `locale` attribute'u `= x` (aynı değer, `User.language` ile birebir) | `clientMetadata.language` + `userAttributes.locale` |
| ResendCode | hiçbir şey (API sözleşmesi değişmedi) | yalnızca `userAttributes.locale` — Cognito ResendCode için ClientMetadata **iletmez** |
| ForgotPassword | yerel sahibin GÜNCEL `User.language`'i → `ClientMetadata` (tek `_resolve` sorgusundan; sahip yoksa/belirsizse HİÇBİR şey) | `clientMetadata.language` (+ varsa `locale`) |
| VerifyUserAttribute / UpdateUserAttribute | — (backend akışı yok) | varsa `locale` |

Lambda'da TEK çözücü (`handler._resolve_language`): izinli
`clientMetadata.language` → izinli `userAttributes.locale` → `tr`. İzin listesi
`email_templates.SUPPORTED_LANGUAGES`; eşleşme BİREBİRdir (katlama/kırpma/
`tr-TR` ayrıştırma yok). Public app client'ta ClientMetadata kimliklendirilmez,
bu yüzden değer yalnızca iki dilden birini SEÇER — şablona, başlığa veya yola
asla girmez. Lambda olay-yereldir: DB/VPC/HTTP araması yok. Log satırı yalnızca
izinli dili ve kaynağını taşır (`lang=en lang_source=locale`).

- **`locale` bir dil otoritesi DEĞİLDİR.** Yalnızca ResendCode'un kayıt dilini
  koruyabilmesi için yazılan bir aynadır; uygulama onu okumaz.
- **Dil değişikliği:** `User.language` sonradan değişirse `locale`
  senkronlanmaz. ForgotPassword güncel `User.language`'i ClientMetadata ile
  taşıdığından (metadata `locale`'i ezer) doğru dilde gelir. ResendCode yalnızca
  onaylanmamış hesapta anlamlıdır ve onaylanmamış hesap dil değiştiremez:
  `User.language`'in kayıt dışındaki üç yazıcısı (`/set-language` girişliyken,
  `_login_fresh`, `PUT /api/v1/account/language`) kimliği doğrulanmış oturum
  ister ve Cognito onaylanmamış hesabın girişini reddeder. Dolayısıyla orada
  kayıt dili kanoniktir (`tests/test_cognito_code_email_language.py` yazıcı
  kümesini sabitler).
- **Eski kullanıcılar:** bu değişiklikten önce kayıt olmuş hesaplarda `locale`
  yoktur → ResendCode (ve metadata'sız her olay) `tr`'ye düşer. Backfill
  yapılmaz; yeni kayıtlar `locale` taşır.
- **Hesap numaralandırması:** ForgotPassword'ün herkese açık yanıtı dil/varlık
  açısından değişmedi; bilinmeyen hesap için dil uydurulmaz.
- **Ön koşul (AWS, 2026-10-06 salt-okunur doğrulandı):** staging
  (`eu-central-1_KH1YUFTCK`) ve prod (`eu-central-1_kaX0SORRK`) havuzlarında
  standart `locale` şemada (String, Mutable) ve backend web client'larının
  `WriteAttributes`/`ReadAttributes` değeri ayarsız (= tüm standart
  attribute'lar yazılabilir). Bir client'a `WriteAttributes` listesi eklenirse
  `locale` DAHİL edilmeli, yoksa SignUp yetkisiz attribute yazımı nedeniyle
  reddedilir (kayıt kırılır).
- **Yayın sırası serbesttir:** Lambda'dan önce backend çıkarsa eski Lambda
  metadata/locale'i yok sayar (TR); backend'den önce Lambda çıkarsa sinyal
  yoktur (TR). Lambda kodu elle, YALNIZCA korumalı
  `scripts/deploy_email_lambda.py` ile güncellenir (ham `sam deploy` değil).

## Hata sözleşmesi — auth ASLA e-posta yüzünden düşmez

- Flask tarafı: `_send_welcome_email` / `_send_password_changed_email` tüm
  gövdeyi try/except'e alır (şablon + DB + gönderim); hata `[AUTH-EMAIL]`
  uyarısıyla loglanır, route yanıtı DEĞİŞMEZ. `email_service` zaten varsayılan
  graceful'dır (loglar, None döner).
- Lambda tarafı: `handler.handler` her hatayı yutar ve olayı geri döndürür —
  aksi halde Cognito SignUp/ForgotPassword çağrısı kullanıcıya hata dönerdi.

### Bedeli ve ALARM (H5)

Yutma sözleşmesi doğrudur ama bedeli ağırdır: trigger havuza bağlı olduğu için
**Cognito artık kendi e-postalarını GÖNDERMEZ**. Lambda kırılırsa (bozuk
`RESEND_API_KEY`, Resend kesintisi, KMS izin kayması, `aws-encryption-sdk` sürüm
atlaması) doğrulama ve şifre-sıfırlama kodları **hiçbir kullanıcıya ulaşmaz**,
ama `/register` ve `/forgot-password` neşe içinde 200 dönmeye devam eder. Yani
kimse kayıt olamaz, kimse şifresini sıfırlayamaz ve hiçbir gösterge kırmızı
yanmaz. Bu, sistemdeki en yüksek sonuçlu / en düşük görünürlüklü arıza modudur.

Bu yüzden `infra/cognito-email-sender/template.yaml` şunları tanımlar:

- **`EmailFailureMetricFilter`** — Lambda log grubunda `[ERROR]` / `[WARNING]` /
  `RESEND_API_KEY` desenlerini sayar (`AxisAI/CognitoEmail EmailSendFailures`).
  Sonuncusu "anahtar yok → sessiz no-op" vakasını yakalar.
- **`EmailFailureAlarm`** — 5 dk içinde ≥1 hata → SNS.
- **`EmailLambdaErrorsAlarm` / `EmailLambdaThrottlesAlarm`** — handler istisnaları
  yuttuğu için Lambda `Errors` metriğine yalnızca handler'a ULAŞAMAYAN arızalar
  düşer (INIT timeout / OOM — 256MB+5s ile bir kez yaşandı).

**DLQ neden yok:** handler sözleşme gereği asla yükseltmez, dolayısıyla Lambda
"başarılı" görünür ve DLQ'ya hiçbir şey düşmez. Yutulan istisna asıl arıza
modudur; doğru enstrüman bu yüzden log metric filter'dır.

Alarm e-postası `scripts/deploy_email_lambda.py --alarm-email <adres>` ile bağlanır
(sarmalayıcı adressiz deploy'u reddeder — adressiz deploy aboneliği SİLER)
ve **SNS onay e-postası tıklanmalıdır**, yoksa abonelik aktifleşmez.

## Loglama / PII politikası

- Loglanır: e-posta türü + trigger, MASKELİ alıcı (`y***@example.com`,
  `email_service.mask_email`), Resend mesaj id'si; Lambda'da ayrıca İZİNLİ dil
  ve kaynağı (`lang=`/`lang_source=`) — ham ClientMetadata/attribute ASLA.
- ASLA loglanmaz: doğrulama/sıfırlama kodları (kodlar yalnızca e-posta
  GÖVDESİNDE — konu satırları loglandığı için konuya da yazılmaz), API
  anahtarları (`_sanitize`), token'lar, şifreler, ham alıcı adresi.

## Ortam değişkenleri

| Değişken | Nerede | Ne |
|---|---|---|
| `RESEND_API_KEY` | Flask `.env` | hoş geldin / şifren-değişti e-postaları (boş → no-op) |
| `EMAIL_FROM_NAME/ADDRESS`, `EMAIL_REPLY_TO` | Flask `.env` | From/Reply-To (varsayılanlar config.py'de) |
| `APP_BASE_URL` | Flask `.env` (opsiyonel) | kullanılmıyor: 2026-12-16'dan beri hiçbir auth e-postası web bağlantısı taşımaz |
| `ResendApiKey`, `AppBaseUrl`, `EmailFrom*` | SAM parametreleri | Lambda'nın kendi kopyaları (`infra/cognito-email-sender/template.yaml`) |

## Deploy gereksinimleri

1. Flask tarafı mevcut yolla gider: `main`'e push → `deploy.yml` (EC2). EC2
   `.env`'inde `RESEND_API_KEY` dolu olmalı.
2. Lambda + KMS: `scripts/deploy_email_lambda.py` (validate → `sam build
   --use-container` → onaylı changeset; runbook: `infra/cognito-email-sender/README.md` §1).
3. Trigger'ı havuza bağlama **manueldir** (havuz IaC'de değil):
   `infra/cognito-email-sender/README.md` runbook'unu izle — özellikle
   `update-user-pool`'un belirtilmeyen alanları SIFIRLADIĞI uyarısını.

Sıralama önemli: routes/şablonlar trigger'dan ÖNCE canlıya çıkabilir (Cognito
o ana dek kendi düz e-postasını göndermeye devam eder); trigger bağlandığı an
tüm kod e-postaları markalı olur.

## Güvenlik değerlendirmesi

- Cognito güvenlik garantileri korunur: kodları/politikaları Cognito üretir ve
  doğrular; uygulama ve Lambda kodu yalnızca İLETİR.
- Hesap numaralandırması: `/forgot-password` jenerik yanıt + (önerilen) app
  client'ta `PreventUserExistenceErrors=ENABLED`.
- KMS anahtarı: Cognito principal'ı `aws:SourceArn`/`aws:SourceAccount` ile bu
  havuza kilitli; Lambda rolü yalnızca `kms:Decrypt`; invoke izni havuz ARN'ine
  kilitli. `ResendApiKey` NoEcho.
- Rate limit: 3/15dk (forgot) + 10/15dk (reset) + Cognito'nun kendi
  `LimitExceededException` throttle'ı.
- Bilinen artık risk (kapsam dışı, bilinçli): sıfırlama mevcut oturumları
  düşürmez; Lambda kırığında kod e-postaları sessiz kesilir (smoke test +
  CloudWatch ile izlenir).

## Prod deploy kontrol listesi

- [ ] `main` merge + EC2 deploy yeşil (`gh run watch`)
- [ ] EC2 `.env`: `RESEND_API_KEY` dolu (hoş geldin/şifren-değişti için)
- [ ] `scripts/deploy_email_lambda.py` — `axisai-cognito-email-sender` stack'i, gerçek
      `RESEND_API_KEY` + abone `--alarm-email` ile; changeset yalnızca
      `Modify EmailSenderFunction`; ardından README §1 deploy-sonrası doğrulama
- [ ] Runbook ile `update-user-pool` (describe → alanları koru → trigger ekle → diff doğrula)
- [ ] App client'ta `PreventUserExistenceErrors=ENABLED` kontrolü
- [ ] Smoke: kayıt → markalı kod maili → verify → hoş geldin → forgot →
      sıfırlama kodu → reset → şifren-değişti → yeni şifreyle giriş
- [ ] Resend dashboard + CloudWatch: maskeli loglar, hiçbir logda düz kod yok
- [ ] `pool-before.json` saklandı (rollback: `--lambda-config '{}'`)

## Test haritası

| Dosya | Kapsam |
|---|---|
| `tests/test_email_templates.py` | 4 şablonun sözleşmesi, marka, kod-konuda-yok, escape |
| `tests/test_email_templates_sync.py` | Flask ↔ Lambda şablon kopyası bayt eşitliği |
| `tests/test_email_service.py` | Resend altyapısı + `mask_email` + maskeli loglar |
| `tests/test_cognito_idp.py` | `forgot_password` / `confirm_forgot_password` sarmalayıcıları |
| `tests/test_password_reset.py` | route'lar: jenerik yanıt, throttle, bildirim maili, e-posta hatası bloklamaz |
| `tests/test_auth.py` | hoş geldin maili: başarıda gider, hatada verify'ı düşürmez |
| `tests/test_cognito_email_sender.py` | Lambda: trigger→şablon, asla-yükseltme, log hijyeni |
| `tests/test_cognito_code_email_language.py` | LP-14 kod e-postası dili: SignUp metadata+locale, ResendCode locale, ForgotPassword sahip dili, çözücü önceliği, enjeksiyon, sorgu sayısı, numaralandırma |

Hepsi hermetiktir: AWS/ağ yok, `aws-encryption-sdk` import edilmez
(`handler._decrypt_code` lazy + monkeypatch), Resend HTTP'si sahtelenir.
