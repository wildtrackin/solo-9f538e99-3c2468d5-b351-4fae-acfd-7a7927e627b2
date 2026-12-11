//============================================================================
// ow_tb.v -- Testbench + cycle-accurate 1-Wire bus/probe model for
// ow_search_master.  All timing is in clk cycles; clk = 1 MHz so one cycle
// is one 1-us tick.
//
// Configuration is passed with plusargs (the Python runner builds them):
//   +NUM=<0..4>
//   +ID0=<16 hex canonical ROM> ... +ID3=...
//   +FAULT_DEV=<-1..3>   (-1 = no injected drop)
//   +FAULT_RND=<r> +FAULT_BIT=<p 1..64>
//   +FETCH_DELAY=<ticks the host waits before raising ready per ID>
//   +TIMEOUT=<cycles>
//   +VCD                 dump ow_sim.vcd in the simulation working dir
//
// Machine-readable result lines on stdout:
//   RESULT_ID  seq=<i> id=<hex> crc_calc=<hex> crc_bad=<0|1>
//   RESULT_END status=<complete|empty|fault> found=<n> fault_bit=<p> ticks=<n>
//   RESULT_TIMEOUT ...
//   MON_RESET_LOW width=<us>
//============================================================================

`timescale 1ns / 1ps

//----------------------------------------------------------------------------
// One shared open-drain bus with up to 4 behavioral probes.
//----------------------------------------------------------------------------
module ow_bus_model (
    input  wire          clk,
    input  wire          rst,
    inout  wire          dq,
    input  [31:0]        num_dev,
    input  wire [255:0]  rom_flat,     // 4 x 64-bit canonical ROM codes
    input  signed [31:0] fault_dev,    // -1 = no injected drop
    input  [31:0]        fault_rnd,
    input  [31:0]        fault_bit
);

    // ---- raw-pin edge detect (same 1 MHz clock; the DUT drives on the same
    // edges, so sampling dq directly is deterministic and catches the 2 us
    // write-1 / read pulses that a long synchronizer chain could swallow). --
    reg dq_prev;
    reg model_drive;   // aggregate drive of this slave model (declared early;
                       // the combinational driver is defined below)
    always @(posedge clk) begin
        if (rst)
            dq_prev <= 1'b1;
        else
            dq_prev <= dq;
    end
    wire fall =  dq_prev & ~dq;   // 1->0 transition first sampled at edge
    wire rise = ~dq_prev &  dq;   // 0->1 transition

    // A slot start is a master-driven falling edge while this model is not
    // itself driving.  This rejects the edges created by our own presence /
    // read-data drives, which otherwise would reset the slot timer mid-slot.
    wire mfall = fall & ~model_drive;

    // ---- slot / low-pulse timers ------------------------------------------
    reg [15:0] slot_t;
    reg [15:0] low_cnt;
    always @(posedge clk) begin
        if (rst) begin
            slot_t <= 16'd0;
            low_cnt <= 16'd0;
        end else begin
            if (mfall)
                slot_t <= 16'd0;
            else if (slot_t < 16'hFFFF)
                slot_t <= slot_t + 16'd1;

            if (dq == 1'b0)
                low_cnt <= low_cnt + 16'd1;
            else
                low_cnt <= 16'd0;
        end
    end

    // ---- protocol phase tracking ------------------------------------------
    localparam [2:0] P_RESET = 3'd0;
    localparam [2:0] P_CMD   = 3'd1;
    localparam [2:0] P_TRIP  = 3'd2;

    reg [2:0]  phase;
    reg [4:0]  rnd;            // current search round (1-based)
    reg [2:0]  cmd_cnt;
    reg [7:0]  cmd_acc;
    reg [6:0]  trip_bit;
    reg [1:0]  trip_ph;         // 0=read A, 1=read B, 2=write direction
    reg [3:0]  match_mask;     // probes matching the path written this round
    reg [3:0]  dev_mask;

    reg [1:0]  cur_role;
    reg [6:0]  cur_bit;
    reg [4:0]  cur_rnd;
    reg        cur_drive;       // aggregate slave drive for current read slot

    reg        pres_active;
    reg [15:0] pres_t;
    reg        pres_drive;

    integer k;
    always @(*) begin
        dev_mask = 4'd0;
        for (k = 0; k < 4; k = k + 1)
            if (k < num_dev)
                dev_mask[k] = 1'b1;
    end

    // canonical ROM bit at search position p (1..64) for probe dev
    function rom_bit_k;
        input integer dev;
        input [6:0]   p;
        integer j, m;
        reg [63:0] r;
        begin
            r = rom_flat[dev*64 +: 64];
            j = (p - 1) / 8;
            m = (p - 1) % 8;
            rom_bit_k = r[56 - (8*j) + m];
        end
    endfunction

    function fault_gone_k;
        input integer dev;
        input [4:0]   rr;
        input [6:0]   p;
        begin
            fault_gone_k = 1'b0;
            if (fault_dev >= 0 && fault_dev < 4 && dev == fault_dev) begin
                if ((rr > fault_rnd) ||
                    ((rr == fault_rnd) && (p >= fault_bit)))
                    fault_gone_k = 1'b1;
            end
        end
    endfunction

    // wired-AND aggregate: does any responding probe pull the line low?
    function ow_read_drive;
        input [1:0] role;
        input [4:0] rr;
        input [6:0] p;
        input [3:0] msk;
        integer d;
        begin
            d = 1'b0;
            for (k = 0; k < 4; k = k + 1) begin
                if (msk[k] && (k < num_dev) && !fault_gone_k(k, rr, p)) begin
                    if (role == 2'd0) begin
                        // read ROM bit: slave drives 0 when its bit is 0
                        if (rom_bit_k(k, p) == 1'b0) d = 1'b1;
                    end else begin
                        // read complement: slave drives 0 when bit is 1
                        if (rom_bit_k(k, p) == 1'b1) d = 1'b1;
                    end
                end
            end
            ow_read_drive = d;
        end
    endfunction

    function pres_aggregate;
        input [4:0] rr;
        integer d;
        begin
            d = 1'b0;
            for (k = 0; k < 4; k = k + 1) begin
                if ((k < num_dev) &&
                    !(fault_dev == k && (rr > fault_rnd)))
                    d = 1'b1;
            end
            pres_aggregate = d;
        end
    endfunction

    function [3:0] match_after_write;
        input [6:0] p;
        input       wr;
        input [3:0] msk;
        reg [3:0]   m;
        begin
            m = msk;
            for (k = 0; k < 4; k = k + 1) begin
                if (m[k] && (k < num_dev) &&
                    (rom_bit_k(k, p) != wr))
                    m[k] = 1'b0;
            end
            match_after_write = m;
        end
    endfunction

    // ---- slave drive to the wire (open drain) -----------------------------
    always @(*) begin
        model_drive = 1'b0;
        if (pres_active && (pres_t >= 16'd30) && (pres_t < 16'd150))
            model_drive = pres_drive;
        else if (((cur_role == 2'd0) || (cur_role == 2'd1)) &&
                 (slot_t >= 16'd4) && (slot_t < 16'd58))
            model_drive = cur_drive;
    end
    assign dq = model_drive ? 1'b0 : 1'bz;

    // ---- protocol FSM -----------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            phase       <= P_RESET;
            rnd         <= 5'd0;
            cmd_cnt     <= 3'd0;
            cmd_acc     <= 8'd0;
            trip_bit    <= 7'd1;
            trip_ph     <= 2'd0;
            match_mask  <= 4'd0;
            cur_role    <= 2'd0;
            cur_bit     <= 7'd1;
            cur_rnd     <= 5'd0;
            cur_drive   <= 1'b0;
            pres_active <= 1'b0;
            pres_t      <= 16'd0;
            pres_drive  <= 1'b0;
        end else begin
            // presence pulse window timer
            if (pres_active) begin
                if (pres_t >= 16'd150) begin
                    pres_active <= 1'b0;
                    pres_t      <= 16'd0;
                end else begin
                    pres_t <= pres_t + 16'd1;
                end
            end

            // Long low pulse ended => reset sequence finished.
            if (rise && (low_cnt >= 16'd400)) begin
                rnd         <= rnd + 5'd1;
                phase       <= P_CMD;
                cmd_cnt     <= 3'd0;
                cmd_acc     <= 8'd0;
                trip_bit    <= 7'd1;
                trip_ph     <= 2'd0;
                match_mask  <= dev_mask;
                pres_active <= 1'b1;
                pres_t      <= 16'd0;
                pres_drive  <= pres_aggregate(rnd + 5'd1);
                $display("MON_RESET_LOW width=%0d", low_cnt);
            end

            // Slot start (master falling edge, sync domain).
            if (mfall) begin
                if (phase == P_TRIP) begin
                    cur_role <= trip_ph;
                    cur_bit  <= trip_bit;
                    cur_rnd  <= rnd;
                    if ((trip_ph == 2'd0) || (trip_ph == 2'd1))
                        cur_drive <= ow_read_drive(trip_ph, rnd,
                                                   trip_bit, match_mask);
                    // advance through the 3-slot triplet
                    if (trip_ph == 2'd2) begin
                        trip_ph  <= 2'd0;
                        trip_bit <= trip_bit + 7'd1;
                    end else begin
                        trip_ph <= trip_ph + 2'd1;
                    end
                end
                // P_CMD / P_RESET falls need no immediate action.
            end

            // Sample write-slot data around mid-slot (t ~ 20 us).
            if (slot_t == 16'd20) begin
                if (phase == P_CMD) begin
                    cmd_acc[cmd_cnt] <= dq;
                    if (cmd_cnt == 3'd7) begin
                        $display("MON_CMD byte=%02h",
                                 {dq, cmd_acc[6:0]});
                        phase    <= P_TRIP;
                        trip_bit <= 7'd1;
                        trip_ph  <= 2'd0;
                    end
                    cmd_cnt <= cmd_cnt + 3'd1;
                end else if ((phase == P_TRIP) && (cur_role == 2'd2)) begin
                    // Search direction write: prune non-matching probes.
                    match_mask <= match_after_write(cur_bit, dq,
                                                   match_mask);
                    if (cur_bit == 7'd64)
                        phase <= P_RESET;
                end
            end
        end
    end
endmodule

//----------------------------------------------------------------------------
// Top testbench
//----------------------------------------------------------------------------
module ow_tb;
    reg clk;
    reg rst;
    reg start;
    wire ready;

    wire        busy;
    wire        done;
    wire [1:0]  status;
    wire [2:0]  found_count;
    wire [2:0]  seq;
    wire [63:0] id;
    wire [7:0]  crc_calc;
    wire        crc_err;
    wire        valid;
    wire [6:0]  fault_bit;
    wire        dq;

    pullup (dq);

    // ---- plusarg configuration -------------------------------------------
    integer num_dev;
    reg [63:0] id0, id1, id2, id3;
    integer cfg_fault_dev, cfg_fault_rnd, cfg_fault_bit;
    integer fetch_delay;
    integer timeout_cyc;
    reg [255:0] rom_flat;

    integer prc;
    initial begin
        num_dev = 3;
        prc = $value$plusargs("NUM=%d", num_dev);
        id0 = 64'h0; id1 = 64'h0; id2 = 64'h0; id3 = 64'h0;
        prc = $value$plusargs("ID0=%h", id0);
        prc = $value$plusargs("ID1=%h", id1);
        prc = $value$plusargs("ID2=%h", id2);
        prc = $value$plusargs("ID3=%h", id3);
        cfg_fault_dev  = -1;
        cfg_fault_rnd  = 1;
        cfg_fault_bit  = 1;
        fetch_delay = 0;
        timeout_cyc = 400000;
        prc = $value$plusargs("FAULT_DEV=%d", cfg_fault_dev);
        prc = $value$plusargs("FAULT_RND=%d", cfg_fault_rnd);
        prc = $value$plusargs("FAULT_BIT=%d", cfg_fault_bit);
        prc = $value$plusargs("FETCH_DELAY=%d", fetch_delay);
        prc = $value$plusargs("TIMEOUT=%d", timeout_cyc);
        rom_flat = {id3, id2, id1, id0};
        $display("CFG num=%0d ids=%016h,%016h,%016h,%016h fault_dev=%0d r=%0d p=%0d delay=%0d",
                 num_dev, id0, id1, id2, id3,
                 cfg_fault_dev, cfg_fault_rnd, cfg_fault_bit, fetch_delay);
    end

    // ---- 1 MHz clock: 1 cycle = 1 us --------------------------------------
    initial clk = 1'b0;
    always #500 clk = ~clk;

    // ---- DUT ---------------------------------------------------------------
    ow_search_master dut (
        .clk(clk), .rst(rst), .start(start),
        .busy(busy), .done(done), .status(status),
        .found_count(found_count), .seq(seq), .id(id),
        .crc_calc(crc_calc), .crc_err(crc_err),
        .valid(valid), .ready(ready), .fault_bit(fault_bit),
        .dq(dq)
    );

    // ---- bus + probes ------------------------------------------------------
    ow_bus_model bus (
        .clk(clk), .rst(rst), .dq(dq),
        .num_dev(num_dev), .rom_flat(rom_flat),
        .fault_dev(cfg_fault_dev), .fault_rnd(cfg_fault_rnd),
        .fault_bit(cfg_fault_bit)
    );

    // ---- host valid/ready BFM with configurable fetch delay ---------------
    reg        ready_r;
    reg [31:0] rdy_cnt;
    assign ready = ready_r;
    always @(posedge clk) begin
        if (rst) begin
            ready_r <= 1'b0;
            rdy_cnt <= 32'd0;
        end else if (valid) begin
            if (ready_r) begin
                ready_r <= 1'b0;
                rdy_cnt <= 32'd0;
            end else if (rdy_cnt >= fetch_delay[31:0]) begin
                ready_r <= 1'b1;
            end else begin
                rdy_cnt <= rdy_cnt + 32'd1;
            end
        end else begin
            ready_r <= 1'b0;
            rdy_cnt <= 32'd0;
        end
    end

    // ---- report each handshake in order -----------------------------------
    always @(posedge clk) begin
        if (!rst && valid && ready)
            $display("RESULT_ID seq=%0d id=%016h crc_calc=%02h crc_bad=%0d",
                     seq, id, crc_calc, crc_err);
    end

    // ---- run tick counter (cycles inside the session window) ---------------
    reg [31:0] run_ticks;
    reg        run_active;
    always @(posedge clk) begin
        if (rst) begin
            run_ticks <= 32'd0;
            run_active <= 1'b0;
        end else begin
            if (start)
                run_active <= 1'b1;
            if (run_active || start)
                run_ticks <= run_ticks + 32'd1;
            if (done)
                run_active <= 1'b0;
        end
    end

    // ---- VCD ---------------------------------------------------------------
    initial begin
        if ($test$plusargs("VCD")) begin
            $dumpfile("ow_sim.vcd");
            $dumpvars(0, ow_tb);
        end
    end

    // ---- watchdog ----------------------------------------------------------
    initial begin
        #(timeout_cyc * 1000);
        $display("RESULT_TIMEOUT ticks=%0d", run_ticks);
        $finish;
    end

    // ---- main stimulus -----------------------------------------------------
    integer start_time, end_time, ticks_us;
    initial begin
        rst   = 1'b1;
        start = 1'b0;
        repeat (10) @(posedge clk);
        rst = 1'b0;
        repeat (10) @(posedge clk);

        @(posedge clk);
        start = 1'b1;
        start_time = $time;
        @(posedge clk);
        start = 1'b0;

        wait (done === 1'b1);
        end_time = $time;
        ticks_us = (end_time - start_time) / 1000;

        repeat (3) @(posedge clk);
        $display("RESULT_END status=%0d found=%0d fault_bit=%0d run_ticks=%0d time_ticks=%0d",
                 status, found_count, fault_bit, run_ticks, ticks_us);
        $finish;
    end

endmodule
