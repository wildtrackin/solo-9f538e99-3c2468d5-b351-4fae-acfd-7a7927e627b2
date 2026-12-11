//============================================================================
// ow_search_master.v
//
// Synthesizable 1-Wire Search-ROM master for the cold-storage gateway.
//
//   * Single clock domain (clk assumed 1 MHz: one clock cycle = 1 us tick)
//   * Synchronous active-high reset (rst)
//   * Open-drain 1-Wire bus (dq): the core only ever drives 0 or releases
//     (1'bz); an external pull-up makes the idle level high.
//   * Standard-speed timing (all constants in microseconds / cycles):
//       - reset low >= 480 us, presence sampled ~70 us after release
//       - slots 61 us (60 us slot + 1 us recovery)
//       - read pulse 2 us, data sampled ~10 us after slot start (< 15 us)
//       - write-1 low pulse 2 us (< 15 us), write-0 low 60 us
//   * Implements the classic Maxim/AN187 Search ROM binary-tree walk with
//     the 0 branch first, bit-serial from ROM bit 0 (LSB of byte 0).
//   * Up to 4 probes; each reported exactly once, in search order.
//   * valid/ready output handshake; the assembled ROM register is the hold
//     register: the FSM parks in S_OFFER until ready, so a slow host can
//     never lose or reorder an ID.
//   * Dallas CRC-8 (poly 0x31 reflected) over the first 56 bits; a mismatch
//     of the 8th ROM byte is still reported with crc_err=1.
//   * No presence pulse      -> status = 1 (empty bus)
//   * Double 1 on a triplet  -> status = 2, fault_bit = position (1..64),
//                              search stops; already handed-out IDs stay;
//                              the half-read ID is never presented.
//
// The 64-bit `id` port uses the conventional ROM byte order
// (id[63:56] = byte 0 / family ... id[7:0] = CRC byte).  Internally the
// search walks transmission order (byte j bit m lives at id bit
// 56 - 8*j + m); tx_index() performs that mapping.
//
// No initial blocks, no latches, no tristate logic inside the core other
// than the open-drain pad assign.
//============================================================================

`timescale 1ns / 1ps

module ow_search_master #(
    parameter integer P_RST_LOW   = 480,  // reset low pulse (us, min 480)
    parameter integer P_RST_WAIT  = 300,  // release -> end of reset phase
    parameter integer P_RST_CAP   = 72,   // sync-domain presence capture
    parameter integer P_SLOT_LEN  = 61,   // slot cycles incl. 1 us recovery
    parameter integer P_RD_LOW    = 2,    // read slot pull-low (us, >= 1)
    parameter integer P_RD_CAP    = 12,   // sync-domain read data capture
    parameter integer P_W1_LOW     = 2,    // write-1 pull-low (us, <= 15)
    parameter integer P_W0_LOW     = 60    // write-0 pull-low (us, slot min)
) (
    input  wire        clk,
    input  wire        rst,          // synchronous, active high
    input  wire        start,        // one-cycle start command
    output wire        busy,
    output reg         done,         // sticky terminal indicator
    output reg  [1:0]  status,       // 0=all IDs found, 1=empty bus, 2=fault
    output reg  [2:0]  found_count,  // IDs handed out so far (0..4)
    output wire [2:0]  seq,         // index of ID currently on `id` (=count)
    output wire [63:0] id,          // reported ROM code, stable while valid
    output reg  [7:0]  crc_calc,     // CRC8 computed over first 7 ROM bytes
    output reg         crc_err,      // 1: ROM byte 7 != CRC8(first 56 bits)
    output reg         valid,        // valid/ready handshake
    input  wire        ready,
    output reg  [6:0]  fault_bit,    // double-1 position 1..64; 0 = none
    inout  wire        dq
);

    //------------------------------------------------------------------------
    // FSM states
    //------------------------------------------------------------------------
    localparam [3:0] S_IDLE    = 4'd0;
    localparam [3:0] S_RST_LOW = 4'd1;
    localparam [3:0] S_RST_WAIT= 4'd2;
    localparam [3:0] S_CMD     = 4'd3;  // send Search ROM command 0xF0
    localparam [3:0] S_RD_A    = 4'd4;  // triplet read #1 (ROM bit)
    localparam [3:0] S_RD_B    = 4'd5;  // triplet read #2 (complement)
    localparam [3:0] S_DECIDE  = 4'd6;  // resolve direction
    localparam [3:0] S_WR      = 4'd7;  // write search direction slot
    localparam [3:0] S_NEXT    = 4'd8;  // advance bit position
    localparam [3:0] S_CRC     = 4'd9;  // CRC + present ID
    localparam [3:0] S_OFFER   = 4'd10; // wait for valid/ready handshake
    localparam [3:0] S_DONE    = 4'd11; // completed / empty
    localparam [3:0] S_FAULT   = 4'd12; // double-1 stop

    localparam [7:0] CMD_SEARCH_ROM = 8'hF0;

    reg [3:0]  state;
    reg [9:0]  tmr;              // cycle timer inside a timing phase
    reg [6:0]  bit_pos;          // current search position, 1..64
    reg [2:0]  cmd_idx;          // command bit index 0..7 (LSB first)

    reg [63:0] rom;              // canonical ROM path / reported ID
    reg [6:0]  last_disc;        // previous pass last zero-discrepancy
    reg [6:0]  last_zero;       // current pass last zero-discrepancy

    reg        bit_a;            // first read of current triplet
    reg        bit_b;            // complement read
    reg        pres_n;           // synchronized presence level (0 = present)
    reg        wr_dir;           // direction to write in S_WR

    // 2-flop synchronizer for the asynchronous open-drain input
    reg        dq_s0, dq_s1;

    assign busy = (state != S_IDLE) && (state != S_DONE) &&
                  (state != S_FAULT);
    assign seq  = found_count;
    assign id   = rom;

    //------------------------------------------------------------------------
    // Bit mapping: search position p (1..64, LSB-first transmission) ->
    // bit index inside the conventional canonical ROM vector.
    //------------------------------------------------------------------------
    function [5:0] tx_index;
        input [6:0] p;
        integer j;
        integer m;
        begin
            j = (p - 1) / 8;
            m = (p - 1) % 8;
            tx_index = 6'd56 - (8 * j) + m;
        end
    endfunction

    //------------------------------------------------------------------------
    // Dallas CRC-8 over ROM bytes 0..6 (transmission LSB-first per byte).
    //------------------------------------------------------------------------
    function [7:0] crc8_rom;
        input [63:0] r;
        integer j;
        integer m;
        reg     [7:0] c;
        reg           b;
        begin
            c = 8'h00;
            for (j = 0; j < 7; j = j + 1) begin
                for (m = 0; m < 8; m = m + 1) begin
                    b = r[56 - (8 * j) + m];
                    if ((c[0] ^ b) == 1'b1)
                        c = (c >> 1) ^ 8'h8C;
                    else
                        c = c >> 1;
                end
            end
            crc8_rom = c;
        end
    endfunction

    wire [7:0] crc_now = crc8_rom(rom);
    wire       cmd_bit = CMD_SEARCH_ROM[cmd_idx];

    //------------------------------------------------------------------------
    // Open-drain pad drive.  Registered FSM state + timer decide the low
    // windows; everything else releases the bus (high via pull-up).
    //------------------------------------------------------------------------
    reg drive_low;
    always @(*) begin
        drive_low = 1'b0;
        case (state)
            S_RST_LOW: begin
                drive_low = 1'b1;
            end
            S_RD_A, S_RD_B: begin
                drive_low = (tmr < P_RD_LOW[9:0]);
            end
            S_CMD: begin
                if (cmd_bit)
                    drive_low = (tmr < P_W1_LOW[9:0]);
                else
                    drive_low = (tmr < P_W0_LOW[9:0]);
            end
            S_WR: begin
                if (wr_dir)
                    drive_low = (tmr < P_W1_LOW[9:0]);
                else
                    drive_low = (tmr < P_W0_LOW[9:0]);
            end
            default: begin
                drive_low = 1'b0;
            end
        endcase
    end

    assign dq = drive_low ? 1'b0 : 1'bz;

    //------------------------------------------------------------------------
    // Input synchronizer
    //------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            dq_s0 <= 1'b1;
            dq_s1 <= 1'b1;
        end else begin
            dq_s0 <= dq;
            dq_s1 <= dq_s0;
        end
    end

    //------------------------------------------------------------------------
    // Main search FSM
    //------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            state         <= S_IDLE;
            tmr           <= 10'd0;
            bit_pos       <= 7'd1;
            cmd_idx       <= 3'd0;
            rom           <= 64'd0;
            last_disc     <= 7'd0;
            last_zero     <= 7'd0;
            bit_a         <= 1'b0;
            bit_b         <= 1'b0;
            pres_n        <= 1'b1;
            wr_dir        <= 1'b0;
            done          <= 1'b0;
            status        <= 2'd0;
            found_count   <= 3'd0;
            fault_bit     <= 7'd0;
            valid         <= 1'b0;
            crc_calc      <= 8'd0;
            crc_err       <= 1'b0;
        end else if (start &&
                     ((state == S_IDLE) || (state == S_DONE) ||
                      (state == S_FAULT))) begin
            // ---- start a fresh search session ----
            state         <= S_RST_LOW;
            tmr           <= 10'd0;
            bit_pos       <= 7'd1;
            cmd_idx       <= 3'd0;
            rom           <= 64'd0;
            last_disc     <= 7'd0;
            last_zero     <= 7'd0;
            bit_a         <= 1'b0;
            bit_b         <= 1'b0;
            pres_n        <= 1'b1;
            wr_dir        <= 1'b0;
            done          <= 1'b0;
            status        <= 2'd0;
            found_count   <= 3'd0;
            fault_bit     <= 7'd0;
            valid         <= 1'b0;
            crc_calc      <= 8'd0;
            crc_err       <= 1'b0;
        end else begin
            case (state)
                //------------------------------------------------------------
                S_IDLE: begin
                    // wait for start
                end

                //------------------------------------------------------------
                S_RST_LOW: begin
                    if (tmr == P_RST_LOW[9:0] - 10'd1) begin
                        tmr   <= 10'd0;
                        state <= S_RST_WAIT;
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_RST_WAIT: begin
                    if (tmr == P_RST_CAP[9:0])
                        pres_n <= dq_s1;       // presence sample (~70 us)
                    if (tmr == P_RST_WAIT[9:0] - 10'd1) begin
                        tmr <= 10'd0;
                        if (pres_n == 1'b0) begin
                            cmd_idx <= 3'd0;
                            state   <= S_CMD;
                        end else begin
                            // No presence pulse -> empty bus, stop.
                            status    <= 2'd1;
                            done      <= 1'b1;
                            state     <= S_DONE;
                        end
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_CMD: begin
                    if (tmr == P_SLOT_LEN[9:0] - 10'd1) begin
                        tmr <= 10'd0;
                        if (cmd_idx == 3'd7) begin
                            cmd_idx   <= 3'd0;
                            bit_pos   <= 7'd1;
                            last_zero <= 7'd0;
                            state     <= S_RD_A;
                        end else begin
                            cmd_idx <= cmd_idx + 3'd1;
                        end
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_RD_A: begin
                    if (tmr == P_RD_CAP[9:0])
                        bit_a <= dq_s1;
                    if (tmr == P_SLOT_LEN[9:0] - 10'd1) begin
                        tmr   <= 10'd0;
                        state <= S_RD_B;
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_RD_B: begin
                    if (tmr == P_RD_CAP[9:0])
                        bit_b <= dq_s1;
                    if (tmr == P_SLOT_LEN[9:0] - 10'd1) begin
                        tmr   <= 10'd0;
                        state <= S_DECIDE;
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_DECIDE: begin : DECIDE_BLK
                    reg dir;
                    reg disc;
                    if ((bit_a == 1'b1) && (bit_b == 1'b1)) begin
                        // Both readings are 1: no device answers this prefix.
                        // Report the position and stop; keep delivered IDs.
                        fault_bit <= bit_pos;
                        status    <= 2'd2;
                        done      <= 1'b1;
                        valid     <= 1'b0;
                        tmr       <= 10'd0;
                        state     <= S_FAULT;
                    end else begin
                        disc = (bit_a == bit_b);   // equality here is 0==0
                        if (!disc) begin
                            dir = bit_a;           // all devices agree
                        end else if (bit_pos == last_disc) begin
                            dir = 1'b1;            // backtrack at last branch
                        end else if (bit_pos > last_disc) begin
                            dir = 1'b0;            // explore 0 branch first
                        end else begin
                            dir = rom[tx_index(bit_pos)]; // replay old path
                        end

                        wr_dir <= dir;
                        rom[tx_index(bit_pos)] <= dir;
                        if (disc && (dir == 1'b0))
                            last_zero <= bit_pos;

                        tmr   <= 10'd0;
                        state <= S_WR;
                    end
                end

                //------------------------------------------------------------
                S_WR: begin
                    if (tmr == P_SLOT_LEN[9:0] - 10'd1) begin
                        tmr   <= 10'd0;
                        state <= S_NEXT;
                    end else begin
                        tmr <= tmr + 10'd1;
                    end
                end

                //------------------------------------------------------------
                S_NEXT: begin
                    tmr <= 10'd0;
                    if (bit_pos == 7'd64) begin
                        state <= S_CRC;
                    end else begin
                        bit_pos <= bit_pos + 7'd1;
                        state   <= S_RD_A;
                    end
                end

                //------------------------------------------------------------
                S_CRC: begin
                    crc_calc <= crc_now;
                    crc_err  <= (crc_now != rom[7:0]);
                    valid    <= 1'b1;          // id == rom is now the offer
                    tmr      <= 10'd0;
                    state    <= S_OFFER;
                end

                //------------------------------------------------------------
                S_OFFER: begin
                    // Park here with id/valid stable until the host handshake.
                    if (ready) begin
                        valid       <= 1'b0;
                        found_count <= found_count + 3'd1;
                        last_disc   <= last_zero;
                        tmr         <= 10'd0;
                        if (last_zero == 7'd0) begin
                            // No zero-discrepancy in this pass: last leaf.
                            done   <= 1'b1;
                            status <= 2'd0;
                            state  <= S_DONE;
                        end else begin
                            state <= S_RST_LOW;  // next search round
                        end
                    end
                end

                //------------------------------------------------------------
                S_DONE, S_FAULT: begin
                    // Terminal; a new start restarts the session.
                end

                default: begin
                    state <= S_IDLE;
                end
            endcase
        end
    end

    // Formal-friendly marker: no latches are inferred because every
    // combinational driver has a default and every state register is
    // clocked and synchronously reset.
endmodule
