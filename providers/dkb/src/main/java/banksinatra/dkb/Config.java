package banksinatra.dkb;

import java.nio.file.Path;
import java.time.Clock;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

record Config(
    String user,
    String password,
    Path destination,
    boolean destinationYear,
    String productId
) {
    private static final Set<String> TRUE_VALUES = Set.of(
        "1",
        "true",
        "yes",
        "on"
    );
    private static final Set<String> FALSE_VALUES = Set.of(
        "",
        "0",
        "false",
        "no",
        "off"
    );

    static Config from(Map<String, String> values, Clock clock) {
        return new Config(
            required(values, "DKB_USER"),
            required(values, "DKB_PASSWORD"),
            Path.of(required(values, "DEST_FOLDER")).toAbsolutePath().normalize(),
            parseBoolean(values.getOrDefault("DEST_YEAR", "false")),
            required(values, "FINTS_PRODUCT_ID")
        );
    }

    private static String required(Map<String, String> values, String name) {
        String value = values.getOrDefault(name, "").trim();
        if (value.isEmpty()) {
            throw new IllegalArgumentException(name + " is required");
        }
        return value;
    }

    private static boolean parseBoolean(String value) {
        String normalized = value.trim().toLowerCase(Locale.ROOT);
        if (TRUE_VALUES.contains(normalized)) {
            return true;
        }
        if (FALSE_VALUES.contains(normalized)) {
            return false;
        }
        throw new IllegalArgumentException(
            "DEST_YEAR requires true/false, yes/no, on/off or 1/0"
        );
    }
}
