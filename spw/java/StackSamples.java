import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import jdk.jfr.consumer.RecordedEvent;
import jdk.jfr.consumer.RecordedFrame;
import jdk.jfr.consumer.RecordedStackTrace;
import jdk.jfr.consumer.RecordedThread;
import jdk.jfr.consumer.RecordingFile;

/**
 * The stack samples of a recording, compactly (spw/stack_samples.py runs this file with the tooling JDK's java and reads its output).
 * `jfr print --json` takes about 3 KB per frame, gigabytes for a few minutes of play. Lines, tab-separated:
 * C id class; S id cut(0/1) class-ids (comma-separated, top frame first); T id java-thread-id name; E event thread-id stack-id;
 * and a last line END count closed|open, so a reader can tell a whole output from a cut one. Id 0 is "none".
 *
 * "open": the JVM was killed before it closed the recording. Its last chunk is then marked as still being written, and the JDK's
 * reader, once it has given every event the chunk holds, waits for more and gives up with STILL_WRITTEN (JDK 25: findNext asks
 * isLastChunk only when the chunk has no event left). What is missing is at most the last second, which was never written.
 */
public final class StackSamples {
    private static final String STILL_WRITTEN = "Recording file is stuck in locked stream state.";

    private final Map<String, Integer> classes = new HashMap<>();
    private final Map<String, Integer> stacks = new HashMap<>();
    private final Map<String, Integer> threads = new HashMap<>();
    private final PrintWriter out;

    private StackSamples(PrintWriter out) {
        this.out = out;
    }

    public static void main(String[] args) throws Exception {
        try (PrintWriter out = new PrintWriter(new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8)))) {
            new StackSamples(out).run(Path.of(args[0]));
        }
    }

    private void run(Path recording) throws Exception {
        long count = 0;
        boolean closed = true;
        try (RecordingFile file = new RecordingFile(recording)) {
            while (file.hasMoreEvents()) {
                RecordedEvent event = file.readEvent();
                String type = event.getEventType().getName();
                if (!type.equals("jdk.ExecutionSample") && !type.equals("jdk.NativeMethodSample")) {
                    continue;
                }
                int thread = thread(event.getThread("sampledThread"));
                int stack = stack(event.getStackTrace());
                out.print("E\t" + type + "\t" + thread + "\t" + stack + "\n");
                count++;
            }
        } catch (IOException e) {
            if (count == 0 || !STILL_WRITTEN.equals(e.getMessage())) {
                throw e;
            }
            closed = false;
        }
        out.print("END\t" + count + "\t" + (closed ? "closed" : "open") + "\n");
        if (out.checkError()) {
            throw new IllegalStateException("could not write the samples");
        }
    }

    private int thread(RecordedThread thread) {
        String name = thread == null ? null : thread.getJavaName() != null ? thread.getJavaName() : thread.getOSName();
        if (name == null) {
            return 0;
        }
        return id(threads, "T", thread.getJavaThreadId() + "\t" + name.replaceAll("\\p{Cntrl}", " "));
    }

    private int stack(RecordedStackTrace trace) {
        if (trace == null) {
            return 0;
        }
        StringBuilder ids = new StringBuilder(trace.isTruncated() ? "1\t" : "0\t");
        List<RecordedFrame> frames = trace.getFrames();
        for (int i = 0; i < frames.size(); i++) {
            String name = frames.get(i).getMethod().getType().getName();
            ids.append(i == 0 ? "" : ",").append(id(classes, "C", name));
        }
        return id(stacks, "S", ids.toString());
    }

    private int id(Map<String, Integer> known, String kind, String value) {
        Integer id = known.get(value);
        if (id == null) {
            id = known.size() + 1;
            known.put(value, id);
            out.print(kind + "\t" + id + "\t" + value + "\n");
        }
        return id;
    }
}
