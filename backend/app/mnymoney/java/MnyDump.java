import com.healthmarketscience.jackcess.*;
import com.healthmarketscience.jackcess.crypt.CryptCodecProvider;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.text.SimpleDateFormat;
import java.util.*;

/**
 * Dump every non-empty table of a password-protected MSISAM (MS Money)
 * database to CSV.
 *
 * Usage: MnyDump <file.mny> <outdir>     password comes from $MNYPW
 *
 * mdbtools cannot read these -- MSISAM adds an encryption layer on top of
 * Jet that only jackcess-encrypt's CryptCodecProvider unwraps.
 */
public class MnyDump {
  static final SimpleDateFormat DF = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss");

  public static void main(String[] args) throws Exception {
    if (args.length < 2) {
      System.err.println("usage: MnyDump <file.mny> <outdir>");
      System.exit(2);
    }
    File src = new File(args[0]);
    Path out = Paths.get(args[1]);
    Files.createDirectories(out);

    String pw = System.getenv("MNYPW");
    if (pw == null || pw.isEmpty()) {
      System.err.println("MNYPW not set");
      System.exit(2);
    }

    try (Database db = new DatabaseBuilder(src)
             .setReadOnly(true)
             .setCodecProvider(new CryptCodecProvider(pw))
             .open()) {
      List<String> names = new ArrayList<>(db.getTableNames());
      Collections.sort(names);
      int written = 0;
      for (String n : names) {
        Table t = db.getTable(n);
        if (t.getRowCount() == 0) continue;
        Path p = out.resolve(n.replaceAll("[^A-Za-z0-9_.-]", "_") + ".csv");
        try (BufferedWriter w = Files.newBufferedWriter(p, StandardCharsets.UTF_8)) {
          List<? extends Column> cols = t.getColumns();
          StringJoiner h = new StringJoiner(",");
          for (Column c : cols) h.add(esc(c.getName()));
          w.write(h.toString());
          w.newLine();
          for (Row r : t) {
            StringJoiner line = new StringJoiner(",");
            for (Column c : cols) line.add(esc(fmt(r.get(c.getName()))));
            w.write(line.toString());
            w.newLine();
          }
        }
        written++;
        System.out.printf("  %-34s %7d rows%n", n, t.getRowCount());
      }
      System.out.printf("%d tables written to %s%n", written, out);
    }
  }

  static String fmt(Object v) {
    if (v == null) return "";
    if (v instanceof Date) return DF.format((Date) v);
    if (v instanceof byte[]) return "0x" + hex((byte[]) v);
    return v.toString();
  }

  static String hex(byte[] b) {
    StringBuilder sb = new StringBuilder();
    int n = Math.min(b.length, 64);
    for (int i = 0; i < n; i++) sb.append(String.format("%02x", b[i]));
    if (b.length > n) sb.append("...");
    return sb.toString();
  }

  static String esc(String s) {
    if (s.indexOf(',') < 0 && s.indexOf('"') < 0
        && s.indexOf('\n') < 0 && s.indexOf('\r') < 0) return s;
    return '"' + s.replace("\"", "\"\"").replace("\r", " ").replace("\n", " ") + '"';
  }
}
