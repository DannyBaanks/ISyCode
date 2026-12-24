// Builds isycompact (see src/compact.zig). ZiGrep's matcher is a real
// dependency, pinned by hash in build.zig.zon, not a copy.
//
//   zig build -Doptimize=ReleaseFast     # zig-out/bin/isycompact
//   zig build test
const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});
    const dep = b.dependency("zigrep", .{});
    const zigrep = b.createModule(.{
        .root_source_file = dep.path("src/search.zig"),
        .target = target,
        .optimize = optimize,
    });
    const imports = [_]std.Build.Module.Import{.{ .name = "zigrep", .module = zigrep }};
    const exe = b.addExecutable(.{
        .name = "isycompact",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/main.zig"),
            .target = target,
            .optimize = optimize,
            .strip = optimize != .Debug,
            .imports = &imports,
        }),
    });
    b.installArtifact(exe);

    const tests = b.addTest(.{ .root_module = b.createModule(.{
        .root_source_file = b.path("src/compact.zig"),
        .target = target,
        .optimize = optimize,
        .imports = &imports,
    }) });
    b.step("test", "Run isycompact unit tests").dependOn(&b.addRunArtifact(tests).step);
}
