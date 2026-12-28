# Changelog

All notable changes to `py-jacoco` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.2] - 2026-12-28

### Fixed
- Removed silent 128 KiB source-file read truncation in `analyze_repository()`: JVM sources are now read in full by default (`max_source_read_bytes=None`), and if a caller configures `max_source_read_bytes`, oversized files emit an explicit truncation warning in `CoverageReport.warnings`.
- Added explicit transitive reachability cutoff diagnostics to `compute_jvm_reachability()` and `analyze_repository()` (`max_transitive_depth: int | None = 2`, `transitive_depth_limit`, `transitive_depth_truncated`, `transitive_truncated_files`, and diagnostic `warnings` whenever deeper reachable production files are cut off by a finite depth cap).
- Promoted content-identified JUnit, TestNG, Kotest, ScalaTest, Spock, SpringBoot, and Quarkus test files located outside `src/main/**` and `src/test/**` (e.g. `qa/checks/VerifyCalc.java`) to `role="test"` (`content_test_annotations`) in `classify_jvm_file()`, using comment/string-stripped scanning so commented-out `@Test` annotations never trigger false promotions.

## [0.2.1] - 2026-12-28

### Added
- Opt-in runtime coverage collection runner (`py_jacoco.collect_coverage`, `py_jacoco.detect_coverage_command`, `py_jacoco.CollectionResult`) and `analyze_repository(..., run_tests=False, timeout_seconds=300)` + `py-jacoco analyze --run-tests --timeout`.
- Auto-detects Maven (`./mvnw` / `mvn -B test jacoco:report`), Gradle (`./gradlew` / `gradle test jacocoTestReport --no-daemon`), and sbt (`sbt --batch coverage test coverageReport`), skips running when fresh JaCoCo/Scoverage artifacts already exist, rejects symlinked wrappers, and fails closed with structured warnings (never fabricating percentages) when tools are absent, fail, or time out.

## [0.2.0] - 2026-12-28

### Added
- Zero-dependency pure-Python JVM comment and string-literal stripper (`py_jacoco.strip_jvm_comments_and_strings`) supporting Java, Kotlin, Scala, and Groovy (line comments, non-nested and nested Kotlin/Scala block comments, backtick identifiers, Java text blocks, Groovy single/triple-single strings, and Kotlin/Scala/Groovy interpolated string expressions).
- Groovy (`.groovy`) and Scala script (`.sc`) support across source discovery, build graph, test classification (including Spock `Specification` tests), and static reachability.
- Top-level public exports for `compute_jvm_reachability`, `parse_jvm_imports`, `strip_jvm_comments_and_strings`, `ParsedJvmImports`, `ReachabilityEdge`, and `ReachabilityResult` (including per-edge `ReachabilityResult.edges` and optional auto-derived `prod_packages`/`test_packages`).

### Changed
- `parse_jvm_imports()` and `compute_jvm_reachability()` now strip comments and string literals before matching imports, declared types, and symbol references, preventing commented-out code and string literals from creating false reachability links.
- `compute_jvm_reachability()` now requires symbol-matched references (or normalized test-stem match) for same-package and wildcard-import links by default (`require_symbol_match=True`), eliminating false links to unrelated sibling classes in the same package while supporting nested-type imports (`Outer.Inner` -> `Outer.java`), Kotlin `*Kt` top-level facades, and multiline Scala grouped imports.

## [0.1.3] - 2026-12-28

### Security
- Hardened `discover_build_graph()` (`pom.xml`, `settings.gradle[.kts]`, `build.gradle[.kts]`, and standard source root discovery) to reject symlinks (both files and intermediate directories) and strictly enforce `repo_root` containment against `../` traversal and absolute paths in `<module>`, `<sourceDirectory>`, `<testSourceDirectory>`, and Gradle `projectDir` overrides.

### Fixed
- Clamped negative Scoverage fallback `statement-count` / `statements-invoked` attributes to non-negative bounds in `parse_scoverage_xml()`.

## [0.1.2] - 2026-12-28

### Security
- Hardened `py_jacoco.xml_safety.parse_xml_safe()` with strict expat DTD/entity callback blockers (`StartDoctypeDeclHandler`, `EntityDeclHandler`, `UnparsedEntityDeclHandler`, `ExternalEntityRefHandler`) and full UTF-16/UTF-32 (LE/BE, BOM and BOM-less) decoding so multi-byte XML payloads can never bypass DTD/ENTITY validation across `bytes`, `str`, and `Path` inputs.
- Hardened `discover_coverage_artifacts()` and `analyze_repository()` to skip symlinked files and directories and enforce realpath containment within `repo_root`.

### Fixed
- Normalized Windows backslash separators (`\`) in `parse_scoverage_xml()` `filename` attributes using `PurePosixPath` so Windows-generated Scoverage XML produces clean basenames on POSIX hosts.
- Rejected missing or non-positive (`nr <= 0`) `<line>` records and clamped negative `mi`/`ci`/`mb`/`cb` and `<counter>` values to `0` in `parse_jacoco_xml()` and `parse_jacoco_csv()`.

## [0.1.1] - 2026-12-28

### Fixed
- Allow valid single-quoted and multiline JaCoCo `<!DOCTYPE report PUBLIC ... "report.dtd">` declarations in `py_jacoco.xml_safety.parse_xml_safe()` while continuing to reject internal DTD subsets (`[...]`, including empty `[]`), `<!ENTITY` declarations, mismatched quotes, unrecognized PUBLIC IDs, external/non-`report.dtd` URIs, `SYSTEM` DTDs, and multiple `<!DOCTYPE` declarations.

## [0.1.0] - 2026-12-27

### Added
- Zero-dependency pure-Python 3.12+ JaCoCo analysis engine supporting `jacoco.xml`, `jacoco.csv`, binary `.exec` (wire format `0xC0C0` v`0x1007`), and Scala `scoverage.xml`.
- Entity-safe stdlib XML parsing rejecting `<!ENTITY` declarations and internal DTD subsets while accepting standard JaCoCo `report.dtd` headers.
- Binary `.exec` reader, writer, and multi-session merger with Java Modified UTF-8 decoding, compact varint probe bitsets, and class compatibility checks.
- Multi-module Maven/Gradle coverage report discovery and merging (`jacoco.xml`, `jacoco-aggregate/jacoco.xml`, `jacocoTestReport.xml`, `scoverage.xml`).
- JaCoCo `check` limit/ratio rule evaluator (`INSTRUCTION`, `BRANCH`, `LINE`, `COMPLEXITY`, `METHOD`, `CLASS` across `BUNDLE`, `PACKAGE`, `CLASS`, `SOURCEFILE`, `METHOD`).
- Multi-module Maven (`pom.xml`) and Gradle (`settings.gradle` / `settings.gradle.kts`) build graph and JVM source root mapper supporting Java, Kotlin, Scala, and Multi-Release JAR directories (`src/main/java11/`).
- Full Java/Kotlin/Scala import and package reachability resolver (`import static`, inner classes, wildcard imports, same-package visibility, transitive closure, zero `[:12]` caps).
- Empirical JVM path-role hygiene protecting `src/main/{java,kotlin,scala}/` from false `samples`/`integration`/`evaluation`/`spec` exclusions while separating `src/testFixtures/`, `test-framework/`, `testsuite/`, and non-executable `src/test/` POJO helpers.
- JVM black-box, SPI (`META-INF/services/*`), and integration harness detection (`@SpringBootTest`, `@QuarkusTest`, `@Tag("integration")`, Arquillian, Testcontainers, `*IT.java`, Ducktape, Playwright, OSS-Fuzz).
- Strict epistemic separation between measured runtime coverage (`mode="runtime"` / `"hybrid"`) and static reachability (`mode="static_reachability"`), with `to_jacoco_csv()` and `to_enaible_json()` serializers.
- Zero-dependency CLI (`py-jacoco` / `python -m py_jacoco`) with `report`, `exec-info`, `merge`, `check`, and `analyze` subcommands.
- Live differential parity harness verified against upstream JaCoCo (`0.00 pp` counter parity) and 7-repo real JVM corpus parity tests.
