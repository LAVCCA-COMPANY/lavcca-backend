# 워커 이미지 취약점 판정 — `lavcca-worker-staging:90ea025` (2026-12-02)

대상: digest `sha256:498b12d55c526ebad804a87c819913d8e729d4ed025e1aee5dba8f449c6b3bed`(run 46828231621, Debian 13.8, FFmpeg 7.1.5-0+deb13u1).
ECR basic scan: CRITICAL 1 · HIGH 19 · MEDIUM 26 · LOW 3. Trivy(수정 가능한 CRITICAL 차단): 0.
근거는 **실제 이미지**를 digest 로 pull 해 `--network none` 컨테이너에서 확인한 것(파일·패키지·`ldd`·FFmpeg 코덱 목록), Debian 보안 추적기,
FFmpeg `release/7.1` 소스다. 이미지 안에서 공격을 재현하지는 않았다 — "도달 불가"는 아래 근거 범위에서만 성립한다.

## 실행 조건(모든 판정의 전제)

- 컨테이너 사용자 `app`(uid 1000), `ENTRYPOINT python worker.py`. Fargate(특권 없음). `/etc/fstab` 비어 있음.
- 외부 입력 = 업로드된 영상 1개(S3). 엔진은 `ffmpeg -i <파일>`·`ffprobe`·`cv2.VideoCapture`로 연다 — **형식·프로토콜 화이트리스트 없음**(아래 권고 1).
- `cv2`(opencv-python 휠)·Pillow 는 자체 번들 라이브러리를 쓴다(Pillow 의 libtiff 도 번들). Python 은 번들 expat(`pyexpat` 이 시스템 libexpat 를 링크하지 않음).

## CRITICAL — CVE-2026-52490 (tiff 4.7.0-3+deb13u3): **도달 불가**

| 확인 | 결과 |
|---|---|
| 취약 코드 | `tools/tiffcrop.c` `process_command_opts()` — **tiffcrop 명령줄 옵션 파싱**. 라이브러리(libtiff.so) 코드가 아님 |
| libtiff-tools / tiffcrop | 미설치 / 없음(`/usr/bin/tiff*` 없음) |
| libtiff6 를 쓰는 것 | `libgdk-pixbuf-2.0-0`의 TIFF 로더만(← `librsvg2-2` ← `libavcodec61`). FFmpeg 은 libtiff 를 링크하지 않음(TIFF 는 FFmpeg 자체 디코더) |
| 사용자 영상 → 취약 경로 | 없음 — 실행 파일이 없고, 라이브러리 경로에는 취약 함수가 없다 |
| 패키지 제거 | 불가 — `libavcodec61` → `librsvg2-2` → `libgdk-pixbuf` → `libtiff6`. 지우려면 Debian FFmpeg 자체를 바꿔야 함 |
| Debian 수정 | trixie `vulnerable`, **`<no-dsa>` (Minor issue)**. sid/forky `4.7.2-1` 에서 수정. 2026-12-02 `apt-get update` 후 후보 = 설치본 |

## HIGH 19건

| 패키지(건수) | 이미지에서 쓰는 곳 | 사용자 영상이 닿나 | trixie 수정본 | 판정 |
|---|---|---|---|---|
| libxml2 (6) | FFmpeg `libavformat`(DASH 디먹서 `xmlReadMemory`), librsvg, mesa/llvm | **닿을 수 있음** — 업로드 파일이 MPD(XML)면 FFmpeg 이 내용으로 DASH 를 고른다. 파서 경로의 `xmlDictAddQString`(86138, 정수 오버플로)은 이론상 도달. `valid.c`(86140)·XInclude(86144)·XPointer(86142)·출력 콜백(86143)·Python 바인딩(74860, 바인딩 미설치)은 DASH 디먹서가 쓰지 않음 | 없음(no-DSA) | **완화 필요**(권고 1) |
| expat (5) | fontconfig·mesa(설정 파일) | 아니오 — 시스템 설정 XML 만 읽음. Python 은 번들 expat | 없음(2건 forky 수정, 3건 전 배포판 미수정) | 낮음 |
| util-linux (4) | `mount`·`nsenter`·SUID `mount`/`umount` | 아니오 — 로컬 사용자·fstab 사용자 마운트 항목·마운트 권한이 필요. fstab 비어 있음, Fargate 에서 마운트 불가 | 없음(no-DSA). Essential 패키지라 제거 불가 | 낮음(권고 3) |
| cjson (3) | `librist4`(FFmpeg `rist://` 프로토콜) | 아니오 — 파일 입력에서는 rist 프로토콜을 열지 않음. 취약 함수(JSON Patch·Compare)도 librist 경로 밖으로 보임(미검증) | 없음(no-DSA) | 낮음(권고 1 로 차단) |
| speex (1) | FFmpeg `libspeexdec` | 아니오 — 취약 함수 `speex_bits_read_whole_bytes`(외부 버퍼). FFmpeg 7.1 은 `speex_bits_read_from` 만 사용(소스 확인, 이미지 바이너리 역분석은 안 함) | 없음 | 낮음 |

## 재빌드 필요 여부: **아니오(지금은 효과 없음)**

- 위 20건 모두 trixie 보안 저장소에 수정본이 없다. 재빌드해도 결과가 같다.
- 그 밖의 보안 업데이트 3개(`libzstd1`, `login.defs`, `passwd`)가 있으나 스캔 결과와 무관하고 베이스 이미지가 digest 로 고정이라 재빌드만으로는 들어오지 않는다.
- 재빌드 조건: Debian 이 위 패키지(특히 libxml2·expat)를 trixie 에 올릴 때, 또는 권고 2 를 할 때.

## 권고

1. **(ai 엔진, 고객 트래픽 전)** FFmpeg·ffprobe 호출에 `-protocol_whitelist file` 과 `-format_whitelist mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi`(필요 형식만)를
   준다. 매니페스트 형식(DASH/HLS)·네트워크 프로토콜이 업로드 파일로 열리지 않게 되어 libxml2·cjson 경로가 닫힌다(세부는 PM 보고).
2. (선택) 최소 FFmpeg(필요 디먹서·디코더만)로 바꾸면 librsvg·mesa·llvm·libtiff 등 의존이 크게 준다(이미지 2.1 GB 의 큰 부분). 별도 작업.
3. (선택, Dockerfile) `chmod u-s /usr/bin/mount /usr/bin/umount /usr/bin/su ...` — SUID 제거로 util-linux 류 로컬 권한 상승 여지를 없앤다.
4. 이 판정은 Debian 이 trixie 에 수정본을 올리면 다시 한다(ECR 재스캔은 이미지당 하루 1회 제한).
