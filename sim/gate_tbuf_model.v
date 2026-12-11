// Simulation model for Yosys generic tristate buffer cell $_TBUF_
// (ports A=data, E=enable, Y=output), used only for gate-level simulation of
// the synthesized netlist together with Yosys simlib.v.  The real design
// infers the same open-drain pad from `assign dq = drive_low ? 1'b0 : 1'bz`.
`timescale 1ns / 1ps
module \$_TBUF_ (A, E, Y);
    input  A;
    input  E;
    output Y;
    assign Y = E ? A : 1'bz;
endmodule
