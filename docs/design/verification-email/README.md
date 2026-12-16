# Verification email — founder design review

Verification presentation only: official holo A + AxisAI wordmark, navy card,
larger selectable six-digit code, one sentence telling the user to enter the
code in the AxisAI app, and a compact footer. There is no button or link: the
former `/verify` CTA led to a 404 on the landing site (2026-12-15), and
verification happens only in the app. The security note follows the sentence. The greeting is always **Merhaba,** (English:
**Hi,**) because Cognito can supply an internal username before onboarding.
No account attributes or authentication behavior change.

| Dark setting | Before | After |
| --- | --- | --- |
| Desktop, 800px | ![Before desktop](previews/before-desktop-dark.png) | ![After desktop](previews/after-desktop-dark.png) |
| Mobile, 390px | ![Before mobile](previews/before-mobile-dark.png) | ![After mobile](previews/after-mobile-dark.png) |

| Light setting | Before | After |
| --- | --- | --- |
| Desktop, 800px | ![Before desktop light](previews/before-desktop-light.png) | ![After desktop light](previews/after-desktop-light.png) |
| Mobile, 390px | ![Before mobile light](previews/before-mobile-light.png) | ![After mobile light](previews/after-mobile-light.png) |

[320px inline-only fallback, images blocked](previews/after-320-tr-light-inline-only.png)
· [English at 320px](previews/after-320-en-dark-full.png)
· [Before HTML](previews/before.html) · [After HTML](previews/after.html)
· [Plain-text fallback](previews/after.txt) · [Layout results](previews/checks.json)

All samples use synthetic name `onboarding` and synthetic code `012345`; no mail
was sent and no verification link was opened. Founder design approval is pending.
Do not merge or deploy to production before founder approval.

## Source and palette

- Backend baseline: `7658e7287a91aa030b95351bbd403a3aa331e462` (production, with
  the `/verify` CTA). The design itself was first reviewed against `bfe132a0`.
- Mobile token source: `axisai-mobile` at
  `c536fbfe3b122e9a08abb7207765f69b3d6efcf0`,
  `lib/app/theme/axisai_tokens.dart` (`AxisAiPalette`) and
  `docs/design/axis-signal/VISUAL_SYSTEM.md`.
- CTA: `#2A62F5`; card: `#0F1628`; code surface: `#151E33`;
  primary text: `#F1F4FB`; secondary text: `#A4AECA`.
  Canvas: `#F3F5FA` in light mode, `#080D1A` in supported dark mode.
- The existing public `https://www.axisaiapp.com/icon-holo.png` is unchanged.
  The local preview artwork was verified byte-identical to that public URL:
  SHA-256 `10a5de3d0f9b0e7eb3e1881dc65a8607afb2a17fcf61ce05f579485a4662ce59`.
  No new remote resources, fonts, or production dependencies.

## Integration and preserved behavior

Source path: Cognito `CustomEmailSender_SignUp` / `ResendCode` →
`infra/cognito-email-sender/src/handler.py` → `verification_code_email` →
`email_sender.send_html_email` → Resend. The same verification template also
serves `VerifyUserAttribute`. The canonical template is
`app/services/email_templates.py`; its Lambda copy remains byte-identical.
This traces the checked-in production integration; no live AWS configuration
was read or changed.

The subject, Cognito code, language selection, sender, recipient, encryption,
expiration, and error handling are preserved. The `/verify` CTA and the plain-text
`/verify` sentence are replaced by "Hesabını doğrulamak için bu kodu AxisAI
uygulamasındaki doğrulama ekranına gir." (EN: "Enter this code on the
verification screen in the AxisAI app to verify your account."). Welcome and
password-changed output is byte-identical to baseline in both languages; the
reset email changes in the same PR (its `/reset-password` CTA was a 404 too) and
is covered by `tests/test_email_templates.py`.

## Validation and client limits

- 441 focused template, language, sender, sync, and Lambda-check tests pass,
  including the full Cognito code-email language suite. Verification tests assert
  name omission; reset tests continue to assert name escaping. Code escaping is
  required for both.
- 102 existing authentication, password-reset, and Cognito regression tests pass.
- 40 browser layout checks pass: TR/EN × light/dark ×
  320/375/390/430/800px × normal/inline-only with images blocked.
  Checks cover horizontal overflow, all six digits including a leading zero,
  code contrast colors, that the only links are the two social links (no CTA,
  no `/verify`), the in-app instruction, and absence of the internal name. Four
  rendered comparisons prove welcome and password-changed unchanged.
- Retains presentation tables, inline colors/spacing, `bgcolor` fallbacks,
  Outlook fixed-width wrapper/font/padding fallbacks, and Apple data-detector
  overrides. Responsive rules use the existing width media query, consistent
  with [Gmail's CSS guidance](https://developers.google.com/workspace/gmail/design/css).
- Previews use Chromium, **not native Gmail, Apple Mail, or Outlook**. Client
  forced color inversion and Outlook's Word engine are not simulated or
  certified. The navy card is readable without head styles; supporting clients
  additionally adapt the surrounding canvas. The image-blocked view retains
  the AxisAI text wordmark, the usable code and the instruction.

Reproduce with existing development dependencies and the unchanged brand image:

```sh
python scripts/render_verification_email_previews.py --brand-mark /path/to/icon-holo.png
```

The renderer blocks network requests and supplies the local mark. HTML previews
keep the original public image URL. It compares the fixed baseline to the current
template, writes PNG/HTML/text previews, and records its checks in `checks.json`.
