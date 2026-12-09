# Sandbox LLM Proxy — Supabase DB TLS(CA) 운영·복구 절차 (D10)

이 문서에는 비밀값이 없다. 인증서는 공개 루트 인증서이며, 지문만 적는다.

## 1. 왜 필요한가
- Proxy(`lavcca-dev-llm-proxy`)는 Supabase pooler(`*.pooler.supabase.com:5432`)에 TLS 로 접속한다.
- 서버 인증서 체인: `*.pooler.supabase.com` ← Supabase Intermediate 2021 CA ← **Supabase Root 2021 CA**(Supabase 자체 CA, 공개 CA 목록에 없음)
- 그래서 Lambda 기본 CA 저장소로는 검증이 실패한다(`db SSLCertVerificationError` → 503 UNAVAILABLE).
  - 2026-12-09 R27 탐침에서 발견했고, R28 에서 수정 후 통과했다.

## 2. 필수 설정
- Secret `lavcca/dev/llm-proxy`(Proxy env `LLM_PROXY_SECRET_ARN`)에 키 **`db_ca_pem`** 이 있어야 한다.
  - 값은 아래 인증서의 PEM 본문 전체다.
- 다른 키: `gemini_api_key`, `db_host`, `db_port`, `db_name`, `db_user`, `db_password`(필수, 코드 `SECRET_KEYS`)
- 코드: `llm_proxy.Db` 가 `ssl.create_default_context(cadata=db_ca_pem)` 로 접속한다.
  - CERT_REQUIRED·check_hostname=True 유지
  - pg8000 이 `server_hostname=db_host` 로 핸드셰이크 → **인증서와 호스트 이름 검증 모두 유지**
- **금지**: TLS 검증 끄기(`CERT_NONE`, `check_hostname=False`), 출처 확인 안 된 인증서 사용

## 3. 인증서
| 항목 | 값 |
|---|---|
| 출처 | Supabase 대시보드 → Project Settings → Database → SSL Configuration → **Download certificate**(`prod-ca-2021.crt`) |
| Subject = Issuer | `C=US, ST=Delware, L=New Castle, O=Supabase Inc, CN=Supabase Root 2021 CA` |
| 유효기간 | 2021-04-28 10:56:53 GMT ~ **2031-04-26 10:56:53 GMT** |
| SHA256 지문 | `80:70:25:AD:50:D4:ED:21:9D:2C:9C:7D:29:9C:00:4F:82:4E:B0:0C:F7:F6:5A:FE:F6:07:D0:7B:72:E6:CA:FA` |

확인 명령(로그인 없음):
```bash
openssl x509 -in prod-ca-2021.crt -noout -subject -dates -fingerprint -sha256
# 서버가 실제로 보내는 루트와 같은지(세 번째 인증서)
openssl s_client -starttls postgres -connect <db_host>:5432 -showcerts </dev/null 2>/dev/null \
  | awk '/BEGIN CERT/{n++} n==3' | sed '/END CERT/q' | openssl x509 -noout -fingerprint -sha256
```
- 만료 전(2031-04 이전)이나 Supabase 가 CA 를 바꾸면 이 절차를 다시 한다.

## 4. Secret 을 다시 만들거나 값을 바꿀 때(복구 절차)
1. 대시보드에서 인증서를 받아 3절 명령으로 지문을 확인한다.
2. 현재 버전 ID 를 기록한다(롤백용).
   ```bash
   aws secretsmanager describe-secret --secret-id <ARN> --query VersionIdsToStages
   ```
3. 기존 JSON 에 `db_ca_pem` 만 더한다.
   - 값은 화면·파일에 남기지 않고 stdin 으로만 넘긴다.
   ```bash
   aws secretsmanager get-secret-value --secret-id <ARN> --query SecretString --output text \
   | python3 -c "import json,sys;d=json.load(sys.stdin);d['db_ca_pem']=open('prod-ca-2021.crt').read();sys.stdout.write(json.dumps(d))" \
   | aws secretsmanager put-secret-value --secret-id <ARN> --secret-string file:///dev/stdin --query VersionId
   ```
4. 키 목록과 기존 값이 같은지 비교한다(값 출력 없이 True/False 만).
5. 5절대로 캐시를 갱신한다.

## 5. Proxy Secret 캐시 갱신
- Proxy 는 Secret 을 실행 환경마다 **만료 없이** 캐시한다(`_clients["secret"]`, DB 연결도 같다).
- 새 값을 바로 쓰게 하려면 현재 설명을 같은 값으로 다시 넣어 새 실행 환경을 띄운다. 설정은 바뀌지 않고 CFN drift 도 없다.
  ```bash
  D=$(aws lambda get-function-configuration --function-name lavcca-dev-llm-proxy --query Description --output text)
  aws lambda update-function-configuration --function-name lavcca-dev-llm-proxy --description "$D"
  aws lambda wait function-updated-v2 --function-name lavcca-dev-llm-proxy
  ```
- RevisionId 가 바뀌었는지, 설정 해시가 같은지 확인한다.
- CFN 으로 Proxy 를 바꾸는 배포(코드·env)도 같은 효과가 있다.

## 6. Secret 버전 롤백
```bash
aws secretsmanager update-secret-version-stage --secret-id <ARN> --version-stage AWSCURRENT \
  --move-to-version-id <이전 VersionId> --remove-from-version-id <현재 VersionId>
```
- 그다음 5절로 캐시를 갱신한다.
- 2026-12-09 기록
  - D10 이전 버전 `2c6e6920-91ca-4ddb-9413-c137e6799fd2`
  - D10 버전 `40f329b6-3d2b-49a8-8238-368540e69e7b`
- 이전 버전으로 되돌리면 DB 접속이 다시 실패한다. 다른 문제를 되돌릴 때만 쓴다.

## 7. 향후 개선 과제(미구현)
- **필수 키 검증**: `SECRET_KEYS` 에 `db_ca_pem` 이 없어, 빠지면 첫 DB 접속 때 503 으로만 드러난다.
  - 시작 시 누락을 명확한 오류로 알리는 검사 추가
- **캐시 만료 정책**: Secret 캐시에 TTL 이 없어 값 교체 뒤 수동 갱신(5절)이 필요하다.
  - TTL 또는 인증 실패 시 1회 재조회 검토
