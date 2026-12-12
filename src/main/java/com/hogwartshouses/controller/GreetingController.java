package com.hogwartshouses.controller;

import com.hogwartshouses.service.RoomService;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;

@Controller
public class GreetingController {

    private final RoomService roomService;

    public GreetingController(RoomService roomService) {
        this.roomService = roomService;
    }

    @GetMapping("/greeting")
    public String greeting(@RequestParam(name="name", required=false, defaultValue="Witches and Wizards") String name,
                           Model model) {
        model.addAttribute("name", name);
        model.addAttribute("rooms", roomService.getAllRooms());
        return "greeting";
    }


}
