package com.hogwartshouses.service;

import com.hogwartshouses.model.Room;
import com.hogwartshouses.service.DAO.RoomDAO;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.util.List;

@Service
public class RoomService {

    @Autowired
    private RoomDAO roomDAO;

    public List<Room> getAllRooms(){
        return roomDAO.getAllRooms();
    }

    public Room createRoom() {
        return roomDAO.createRoom();
    }
}
