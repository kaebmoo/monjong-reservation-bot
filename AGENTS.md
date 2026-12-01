# Mon Jong Reservation Bot

- Maintain Python 3.11 compatibility and use the normal CLI entry points.
- Use synthetic data in tests. Keep traveler data, credentials, identification files, and browser artifacts out of source, Git, and logs.
- Keep the website analysis in sync with confirmed behavior. Record unverified steps explicitly.
- Use offline fixtures for form, upload, and submission tests. Live discovery and development checks stop before personal entries unless the user authorizes a specific assisted browser test, and stop before a real confirmation.
- Require explicit operator authorization for traveler declarations in assisted previews. Keep CAPTCHA/OTP manual and the live submission connector disabled until the site permits automated submission and the workflow is verified.
